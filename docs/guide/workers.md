# Workers: running agents' steps away from the engine

A worker is a program that runs agents' steps for a Foreman server
(ADR-0047 §4). The engine, the workflows, the gates and the records stay on
the server. The worker connects out to the server over HTTP, takes a step,
starts the harness (Claude Code or Codex) on its own machine, and sends back
what the harness does.

**What works today, and what does not.** A project can send its agents'
steps to a worker on another machine: the repository travels as git bundles
(FOR-202) and the model's key stays on the server (FOR-201). It has run on
Linux (WSL included, 2026-12-05). On Windows the worker's own parts are tested
in CI on a Windows machine (FOR-205), its own checkouts included: carrying a
stopped step's uncommitted work forward runs there too (FOR-228,
`docs/TESTING.md`), and a whole task was developed by Claude
Code under a Windows worker on 2026-12-05. What a worker does not do yet is listed at the end.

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
that user alone. The machine needs `git`, the harness (Claude Code), and
this package; it needs no database and no forge credential.

`enrol` also checks the machine: `git`, the harness, and on Linux the
sandbox's `bubblewrap` and `socat`, which a review step needs. They are system
packages, so installing Foreman does not bring them. What is missing is
listed, and `enrol` offers to install it with the machine's package manager
(apt, dnf, pacman, zypper or apk, through `sudo`): it shows the command and
asks first, and `--yes` skips the question. `foreman worker setup` does the
same at any time, and `setup --check` only reports. The harness is not a
package: it is named with where to get it.

The server's own machine needs the same programs for the steps it runs
itself: `foreman db setup` ends with the same check, and `foreman worker
setup` works there too.

A worker keeps its own clones and checkouts, in
`~/.local/share/foreman/worker/` (or `$XDG_DATA_HOME/foreman/worker/`). A
worker on the server's own machine can work in the server's checkouts
instead: enrol it with `--shared-disk`. `run` waits for steps until it is stopped; `run --once` runs
one step and ends. `foreman worker forget` removes the credential from the
machine.

| Command | Where | What it does |
|---|---|---|
| `foreman worker add <name>` | server | makes the worker, prints its one-time token |
| `foreman worker list [--json]` | server | the workers, their labels, when each was last seen and the step each runs (its task, or the sprint whose workflow instance it belongs to, project and since when) |
| `foreman worker revoke <name>` | server | ends it: no more steps, and the step it runs is lost |
| `foreman worker enrol --server URL --token T [--shared-disk]` | worker | exchanges the token for the credential |
| `foreman worker run [--once] [--self-update]` | worker | takes steps and runs them; with `--self-update`, keeps its checkout at the server's commit |
| `foreman worker setup [--check] [--yes]` | worker | installs the programs a worker needs |
| `foreman worker pass-env [NAME...]` | worker | names variables of the machine given to every step |
| `foreman worker allow-unsandboxed [--off]` | worker | lets a step that should be sandboxed run without one here, where the machine has none and the project allows it |
| `foreman worker stop` | worker | ends the running step now and takes no more, also after a restart |
| `foreman worker resume` | worker | lets a stopped worker take steps again |
| `foreman worker status` | worker | whether it is enrolled, stopped, and starts at login |
| `foreman worker install [--no-stop-key] [--self-update]` | worker | starts the worker at login (never set up unless asked for) |
| `foreman worker uninstall` | worker | stops starting it at login |
| `foreman worker forget` | worker | removes the credential from this machine |

## A worker on Windows

The same two commands, in PowerShell or `cmd`, from a checkout with its own
virtual environment:

    python -m venv venv
    venv\Scripts\pip install -e .
    venv\Scripts\foreman worker enrol --server <the server's address> --token <the token>
    venv\Scripts\foreman worker run

The machine needs Python 3.12 or newer, Git for Windows (`foreman worker
setup` installs it with `winget`) and Claude Code, which runs its commands in
Git Bash. What is different there:

- **The harness and everything it starts are in a Windows job object.**
  Stopping a step ends all of it, and it all ends if the worker dies or its
  window is closed. The harness is created suspended, put in the job, then
  let run, so nothing it starts is outside the job
  (`foreman/runner/process_windows.py`).
- **Ctrl-C is answered at once.** Windows does not cut a wait short for a
  signal, so the worker runs on a thread of its own and the main thread waits
  in half-second turns (`run_until_interrupted`, FOR-211).
- **Claude Code is found as `claude.exe` or as npm's `claude.cmd`.**
- **The worker's clone keeps the server's line ends** (`core.autocrlf=false`)
  and allows long paths (`core.longpaths=true`), whatever the machine's git
  is set to.
- **There is no sandbox.** Foreman's sandbox is Claude Code's on Linux
  (bubblewrap). A step that must be sandboxed (a review) fails on a Windows
  worker before any agent runs. Keep such steps on the server:

      foreman config <project> --set sandboxed_steps_run_on=engine

  The server then runs the project's sandboxed steps itself, on its own copy
  of the branch, and sends the others to the worker.

  A review on the server cannot build or run what only the worker's machine
  has (a Windows toolchain, a program it tests against). Where that matters
  more than the sandbox, the step can run on the worker without one. Two
  people must say so, each on their own side:

      foreman config <project> --set sandboxed_steps_run_on=worker_unsandboxed   # the project
      foreman worker allow-unsandboxed                                           # on the worker's machine

  The step then runs on that worker in its own copy of the branch, with no
  sandbox, and its record carries an `agent.unsandboxed` event saying so. It
  reaches what the worker's user reaches on that machine. A machine that has
  the sandbox always uses it, and without both permissions the step fails as
  before. `foreman worker allow-unsandboxed --off` takes the permission back;
  `foreman worker status` shows it.
- **The worker's files** are in `%USERPROFILE%\.config\foreman\` and
  `%USERPROFILE%\.local\share\foreman\worker\`.

The server itself runs on Linux only.

## Sending a project's steps to a worker

Host-level settings, set at the server's terminal:

    foreman config <project> --set steps_run_on=worker
    foreman config <project> --set worker_labels=windows,cad

- **`steps_run_on`** is `engine` (the default: the engine starts the harness
  itself) or `worker`.
- **`worker_labels`** are the labels a worker must have to take this
  project's steps. Empty: any worker that serves the project.
- **`tests_run_on`** is `engine` (the default: the test step runs the
  project's `test_command` on the server, in the task's worktree) or `worker`
  (below).
- **`sandboxed_steps_run_on`** is `worker` (the default: a sandboxed step
  goes where the others go), `engine` (the server runs it), for a project
  whose workers have no sandbox, or `worker_unsandboxed` (it goes to a worker
  and runs without the sandbox where the machine has none and its owner
  allows it; "A worker on Windows" above).

With `steps_run_on=worker` and no worker running, a step waits. The task's
activity says so after 15 seconds, and a person's Stop still ends it.

## Tests on a worker

A project whose tests need what only the worker's machine has (Windows, an
installed program, a licence) runs them there:

    foreman config <project> --set tests_run_on=worker

- **The test step sends the project's `test_command` to a worker** with the
  project's labels, and to the worker that ran the task's last step when it
  can. It is run with the machine's own shell: a login `bash`, or Windows'
  command interpreter on Windows, so the command is written for that.
- **It runs in a throwaway copy of the commit the server holds,** not in the
  agent's checkout: what is tested is what was committed, and nothing the
  tests leave behind stays. A build starts clean each time.
- **Output comes back as it is written,** and the JUnit reports the command
  wrote to `FOREMAN_TEST_REPORT_DIR` are sent to the server and counted there
  as a local run's are (4 MB of reports at most).
- **The task's base commit travels in `FOREMAN_TASK_BASE`.** A worker's copy
  is a detached checkout of the task's commit and holds no local or remote
  branches, so a command there cannot ask git for a merge base against the
  default branch. For every task command—both `tests_run_on=worker` and a
  `_builtin:command` step with `steps_run_on=worker`—the server works out the
  single merge base of the task's `HEAD` and the project's default branch and
  sends it in the step's environment (`AgentRunConfig.env`, which already
  travels to the worker and is merged with `FOREMAN_TEST_REPORT_DIR` by
  `CommandRunner`). Because the base is an ancestor of `HEAD`, the commit is
  already in the worker's copy and `git diff --name-only "$FOREMAN_TASK_BASE"
  HEAD` works there just as on the server. When there is no single base
  (unreadable default branch, unrelated histories, or several merge bases),
  `FOREMAN_TASK_BASE` is not set and the command still runs.
- **The command has the worker's own environment,** so a variable set on
  that machine reaches the tests. The tests also get `FOREMAN_AGENT_STEP`, under
  which `foreman` refuses a person's commands; a command step does not. The git
  hooks that the worker's own git commands start get it too.
- **A worker that is lost is tried again; one that stays lost, or a command
  that cannot be started, blocks the task.** That is not the tests failing,
  and the developer is not sent back. Unblock runs the tests again, not
  develop ("When the link to a worker drops").
- **A sprint's check runs on a worker too** (FOR-309,
  `docs/adr/ADR-0057-sprint-step-on-a-worker.md`): a sprint workflow's
  `_builtin:run_tests` step follows `tests_run_on` and its `_builtin:command`
  step follows `steps_run_on`, running its own `command` line (not
  `test_command`) in a throwaway copy of the default branch's head under the
  project's `worker_labels` (without `FOREMAN_TASK_BASE`). Its run, events and
  result fact belong to the sprint's workflow instance with no task. With no
  matching worker running, the sprint waits and says what it waits for until
  one arrives; a worker lost mid-check retries and leaves the sprint at its
  step rather than failing the check. Declared `needs` resources are held and
  renewed under the sprint's instance (pinning to the resource's worker when
  applicable), and `foreman resource hold` works inside a sprint step as well.
- The time limit (`test_timeout_seconds`, or a command step's `timeout_seconds`)
  is kept by the worker, and a person's Stop ends the command and what it started.

A copy is removed when its step ends and before the next one is made. Git
writes its objects read-only and Windows will not delete a read-only file, so
the worker makes them writable first (`remove_tree`, FOR-209).

## Variables of the worker's machine

An agent's harness is started with a short list of the machine's variables
(`foreman/runner/env.py`), so a token in the worker's shell does not reach an
agent. The machine's owner names the others an agent needs, such as where a
program is installed:

    foreman worker pass-env BRICSCAD_DIR DOTNET_ROOT
    foreman worker pass-env                   # lists them
    foreman worker pass-env --remove DOTNET_ROOT

The names are kept in the worker's file; the values are read from the
worker's environment when a step starts. What the server sets for a step
wins. `foreman worker run` reads the list when it starts.

## Stopping a worker at its machine

A worker runs agents on somebody's computer, and that person must be able to
stop it there, without the server and without the dashboard:

    foreman worker stop       # from any terminal on the machine
    foreman worker resume
    foreman worker status

`stop` writes a file beside the worker's credential (`worker.stopped`). The
running worker looks for it every second: it ends the step it runs and
everything the step started, tells the server the step was stopped at the
machine (the server treats it as a step whose worker was lost, not as a
failure of the agent's work), and takes no more steps. While stopped it does
not ask the server for anything: `foreman worker list` on the server shows
when it was last seen.

A worker is seen at every call it makes: its polls, and, while it runs a
step, the step's renewals, events and finish, which carry the step's
credential rather than its own. The time is written at most every ten
seconds (`WORKER_SEEN_EVERY`), so a worker in a step never looks older
than its last renewal (every 15 seconds) and a few seconds more.

The stop is a file, so it holds across a restart of the program and of the
computer: a worker started while stopped, by hand or at login, waits and
takes nothing until `foreman worker resume`. Closing the worker's terminal
also ends its step, but does not stop the next start from taking one.

## Starting a worker at login

Off unless asked for. On a computer a person also works on, a worker that
comes back by itself after every restart is not theirs to control; on a
machine kept for Foreman it is what is wanted.

    foreman worker install      # start `foreman worker run` when you log in
    foreman worker uninstall

On Windows it writes `foreman-worker.cmd` in the user's Startup folder (no
administrator rights, no service). On Linux it writes a systemd user unit,
`~/.config/systemd/user/foreman-worker.service`, and says the `systemctl
--user enable --now` line to run. Both start this checkout's own `foreman`.

On Windows, `install` also adds a Start Menu shortcut, "Stop Foreman worker",
with the key **Ctrl+Alt+F12**: pressing it runs `foreman worker stop`.
`--no-stop-key` leaves it out. A started worker honours the stop file first,
so stop, restart and it stays stopped.

## A worker that keeps itself up to date

Off unless asked for. A worker runs Foreman's own code, and that code
changes; without this, a person at the worker's machine pulls and restarts
by hand after each change.

    foreman worker run --self-update
    foreman worker install --self-update    # the same, at login

The server says, at each answer to a poll, the commit of Foreman it runs (its
checkout's `HEAD` when it started). With the flag, a worker started from a
git checkout of Foreman looks at it **when it has no step**:

- **The same commit, or one its own checkout already holds** (it is ahead)
  while the checkout is still on the commit the worker started from: nothing
  is done.
- **The checkout was moved under it** (a person pulled it by hand): when the
  checkout is no longer on the commit the worker started from and holds the
  server's commit, nothing is pulled; the install step runs when
  `pyproject.toml` changed, and the worker starts again onto its checkout
  (reported as `updated`). When that install step fails, the checkout is
  left as it is and the report says the worker runs older code than its
  checkout.
- **Behind:** it runs `git pull --ff-only` in its checkout, checks that the
  server's commit is now in the checkout's history (being ahead of it is
  fine, and the report says so), then runs the install
  step (`pip install -e <checkout>`, with the interpreter it runs on) when
  `pyproject.toml` changed; an editable install reads changed code without
  it. Then it ends its loop and starts again with the same arguments. On
  Linux the process is replaced (`exec`), so a systemd unit keeps it; on
  Windows the new program starts in the same console and the old one waits
  for it and ends with its exit code.
- **The checkout has changes to tracked files:** nothing is done; they are a
  person's. Files git does not track do not count.
- **The pull fails** (the branch went another way, the remote cannot be
  reached, it wants a name or a password, it takes more than five minutes)
  or **brings nothing newer** (the server runs a commit that is not
  on the checkout's branch): the checkout is left as it is.
- **The pull brings commits, but not the server's** (`server_commit_missing`:
  the checkout is on another branch, tracks a fork, or the remote does not
  have the server's commit yet): the checkout is put back where it was
  (`git reset --keep`) and the worker does not start again. The report names
  the branch and what it tracks.
- **The install step fails:** the checkout is put back where it was
  (`git reset --keep`), and the worker goes on with the code it runs.
- **The checkout cannot be put back** (`rollback_failed`): after either of
  the last two, the worker checks that the checkout is where it was. When it
  is not, it says so as an error in its log and to the server, does not
  start again, and goes on with the code it runs; put the checkout right by
  hand.

Git is run for this so that it can ask nobody anything: with no input, no
terminal prompt (`GIT_TERMINAL_PROMPT=0`), no credential dialog
(`GCM_INTERACTIVE=never`, an askpass program that answers nothing) and ssh
in batch mode (`GIT_SSH_COMMAND`, unless the environment or the checkout's
`core.sshCommand` already says how ssh is run). A remote that needs a
password a helper does not hold is a failed pull at once, not a wait nobody
sees. A pull or an install step that takes too long is ended with every
process it started.

Each outcome but "nothing is done" is written to the worker's log and sent to the
server (`POST /worker/self-update`); `foreman worker list` shows the last
one with its time, and `--json` has it as `self_update`. The server keeps
the message as one line with no control characters. A server older than the
worker refuses an outcome it does not know (`server_commit_missing`,
`rollback_failed`); the worker's log still has it. One that did not
update is tried again for the same server commit every ten minutes
(`RETRY_SECONDS`), so cleaning the checkout or fixing its remote needs no
restart.

Its limits:

- **Never during a step.** A worker that is always busy is updated after its
  step ends, when a poll finds no other.
- **A checkout only.** A Foreman installed as a package (not from a git
  checkout, or inside some other repository) says `--self-update does
  nothing here` at start and runs as it is.
- **The checkout's own branch and remote.** It pulls what the checkout's
  branch tracks; a server that runs an unpushed commit, or another branch,
  is "nothing newer" (or `server_commit_missing`, when the pull brought
  other commits and was undone) until that commit is on it.
- **Credentials nobody has to type.** The remote must be readable with what
  is stored: a credential helper, an ssh key with no passphrase or one an
  agent holds. Anything that would ask is a failed pull.
- **A checkout moved by hand is noticed within ten minutes,** not at once,
  when the worker had already seen that it was ahead of the server.
- **On Windows each update leaves one more process.** The old program waits
  for the new one, so after several updates the worker is a chain of
  processes, one waiting on the next, until it is stopped and started.
- **A server that is not a checkout names no commit,** and its workers do
  nothing.
- **It follows the server, not the remote:** a worker is updated when the
  server runs newer code, so restart the server after pulling its own
  checkout.
- **A stopped worker** (`foreman worker stop`) asks the server nothing and
  updates nothing.
- **On Windows the install step may be refused** while `foreman.exe` is
  running; the checkout is then put back and the log says so. Only a change
  to `pyproject.toml` runs it.
- **A worker started with `--once`** updates only when its poll finds no
  step, and starts again with `--once`.

## How a step travels

| Call | What it does |
|---|---|
| `POST /worker/enrol` | the one-time token for the worker's credential (`fmw_...`) |
| `POST /worker/poll` | held open up to 50 seconds; answers with a step the worker may take, or nothing, and the commit the server runs (`server_code`) |
| `POST /worker/self-update` | what a worker with `--self-update` did when it looked at that commit; the last is kept |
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
- **A step belongs to a task, or to a sprint's workflow instance.** Poll and
  acquire answer its `task_id` and its `instance_id`; a step of a sprint's
  instance has no task (`task_id` null). Its events, renewals, resource holds
  and end are taken as a task's; the worker keeps its copy under the instance,
  and the gateway counts its tokens by its sprint (FOR-278, FOR-309,
  `docs/adr/ADR-0057-sprint-step-on-a-worker.md`). A sprint's command and test
  checks travel this path when `tests_run_on=worker` or `steps_run_on=worker`;
  workers of the version before run them cleanly in a throwaway copy (or, if
  too old to have a `command` runner, refuse with a clear reason), leaving
  nothing running or leased.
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
- **A step outlives the engine that sent it, and a person's change sees it.**
  While a worker still runs a step of a task, a move, a done, a cancel, a
  reopen, an unblock, a delete or another change of the task that takes its
  hold is refused and names the worker, and a block waits. Wait
  for the step to end, or run `foreman worker stop` on that machine. A step
  no worker took, or whose worker stopped renewing, is cancelled by the change
  (`the-ledger-of-moves.md`).
- **Retries stay on the server.** The worker runs one attempt and reports how
  it failed; the server decides to retry, to wait for a usage limit, or to
  give up, as it does for a harness it starts itself.
- **A worker posts what its harness did, and nothing of the server's.** A
  batch of a step's events is refused whole, with the reason, unless every
  event is one a worker's stream may carry (FOR-298; it was a refusal of
  `engine.*` alone, FOR-F121). The check is `domain/workers.py`
  `refused_worker_event`; see "What a worker's stream may carry" below. The
  refusal also ends the step ("When the server refuses a worker's events").
- **A claim that is answered with an error leaves the step waiting** (FOR-375).
  What can fail is read before the step is given; after that only the
  machine's notes are added, and when they cannot be, the worker gets the step
  without them and the run records `engine.step_notes_failed` with the error.
  A worker the server failed to give a step waits five seconds before it asks
  again.
- **What a step ran with is not kept.** When the server has read a step's
  events they are its own records, and the step's row keeps only who ran it
  and how it ended.

### What a worker's stream may carry

| Type | What it is | Read by the server as |
|---|---|---|
| `agent.*` (`agent.started`, `agent.session`, `agent.message`, `agent.tool_use`, `agent.tool_result`, `agent.command`, `agent.command_result`, `agent.file_change`, `agent.cost_update`, `agent.rate_limit`, `agent.raw_output`, `agent.completed`, `agent.error`, `agent.killed`, `agent.unsandboxed`) | what the harness did, as the runner reads it on the worker | the run's record of its agent: its session, cost, tokens, commands and their exit codes. A review's `review.command` facts (`engine_saw`) are read from these as for a harness on the server; on a worker, they are what the worker's runner read of its harness |
| `agent.given_part` | a message the worker added after the text it was handed (its checkout's note about conflict markers or the ref holding a conflicting default branch commit): `name`, `text`, `place` `message`, `by` `worker` (the last two may go unsaid), and no other field | the worker's word: the fact `step.added`, level `worker_said`, actor `worker:<name>`. It never changes `runs.prompt_text` or `step.given` |
| `signal.*` | what the agent signalled (a finding, a task, progress, a blocker) | the agent's word (`agent_said`), as on the server |
| `command.*` (`command.started`, `command.output`, `command.finished`) | what a command a step runs on the worker printed | the step's output |

Refused, with the batch:

- any other type: `engine.*` (what the engine ran or saw), `workflow.*`,
  `gate.*`, `task.*` and the rest, which would read as the engine's;
- the `agent.*` types the server says itself of a step on a worker:
  `agent.prompt` (the text it handed over), `agent.infra_error` (its retry
  loop's failed attempt and which text the next is sent, `next_sends`:
  retries stay on the server), `agent.worker_acquired` and
  `agent.worker_waiting` (which worker took the step, the wait for one) and
  `agent.tick`;
- an `agent.given_part` with another place (`template`, `field`,
  `section`), another author, another field, or no name or text.

An allow-list of three prefixes, with the server's own types and the one
payload a worker states about what was given checked, is the shape: it is
small, it replaces the refusal of `engine.*` rather than sitting beside it,
and a type a runner adds under `agent.*` passes without a change here. The
payload of an `agent.*` event is not checked field by field: it is what the
worker's harness did, and the server reads it as such, never as something
it ran.

## When the link to a worker drops

A worker renews its step's lease every 15 seconds. When the server hears
nothing for the length of the lease (the worker's link dropped, its machine
slept or went away), the step is lost. What happens then (FOR-212):

- **The step is sent to a worker again,** up to `max_infra_retries` times (3
  by default), for an agent's step and for the test step alike. The task's
  steps go to its own worker, which takes one step at a time: when it is back
  it is refused on the lost step, ends that harness, and takes the step
  again. An agent carries on in its session; what it had committed is on the
  task's branch. The task page shows each attempt (`agent.infra_error`, or a
  line in the test output).
- **A step that stays lost blocks the task at that step.** The block carries
  a `workflow.step_lost` event, and `foreman task unblock` runs that step
  again: a lost review does not send the task back through develop and the
  tests. The same holds for any agent's step the infrastructure failed after
  its retries, and for tests no worker could run.
- **A project on an unreliable link gives its workers longer:**

      foreman config <project> --set worker_step_lease_seconds=900

  The default is 180; it takes 60 to 86400. Until the lease runs out the
  worker keeps working and holds what it has to send; once it is back, it
  sends it and nothing is lost. The cost of a long lease is that a machine
  that is really gone is noticed that much later.

## When the server refuses a worker's events

No event a worker of this version sends is refused, so this takes a faulty
worker or one of a newer version than the server. A refused batch (an event a
worker may not post, or a body that cannot be read) ends the step at once
(FOR-375):

- **The run says so, with the reason:** its `agent.error` event carries
  `events_refused` and "The server refused the events the worker box sent for
  this step, and ended it: ...", and so do the run's detail and the task's
  block. For a test or command step it is why the command could not be run.
- **The step is not sent to a worker again by itself:** the same events would
  be refused again. The task is blocked at that step, as one whose worker was
  lost, and Unblock runs it again. Bring the worker and the server to the same
  version first (`foreman worker run --self-update` does that).
- **No result is taken from that stream,** even when the step's end was read
  before the refused batch. The worker ends its harness and sends no commits.

## The model gateway: model keys stay on the server

An agent on a worker reaches its model through the server (ADR-0047 section
7, FOR-201). The worker's machine holds no model key.

- **Give the server the key,** on the server's machine:

      foreman gateway set-key anthropic      # the key is typed unseen, or piped in
      foreman gateway status

  It is kept in `gateway.toml` in Foreman's configuration directory
  (`~/.config/foreman/`), readable by that user alone. The server reads it at
  each request, so nothing is restarted. The server's environment variable
  `FOREMAN_GATEWAY_ANTHROPIC_API_KEY` wins over the file. `--url` (or
  `FOREMAN_GATEWAY_ANTHROPIC_URL`) sends the requests to another address, such
  as a company's own proxy.
- **Each step gets a gateway credential** (`fmg_...`) when a worker takes it.
  The worker starts Claude Code with `ANTHROPIC_BASE_URL` set to the server's
  relay (`<server>/api/v1/gateway/anthropic`) and that credential as
  `ANTHROPIC_AUTH_TOKEN`. The machine's own `ANTHROPIC_*` variables, sign-in
  token and provider switches are kept from the harness, and a sign-in saved
  on the machine is not used: the credential comes first.
- **The relay puts the server's key on the request** in place of the
  credential, sends it to the model's API and passes the answer back as it
  arrives. It lets through messages, token counting and the list of models,
  and nothing else of the API.
- **The credential opens the relay and nothing else,** and only while its
  step runs: when the step ends, is stopped, or its worker stops renewing, the
  agent reaches no model. The agent can read its own environment, so this is
  not the step's own credential: it cannot send events or end the step.
- **Tokens are counted on the way through,** for each step, task and model,
  from what the model's API reports:

      foreman gateway usage [<project>]

  The count is the server's own; it does not rest on what the worker says.
  Cost is still the harness's own figure in the run's record.
- **The server never sends a model key to a worker.** Variables that hold one
  (`ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_OAUTH_TOKEN`,
  `OPENAI_API_KEY`, `CODEX_API_KEY`, `AWS_BEARER_TOKEN_BEDROCK`) are taken out
  of a step's environment before it is queued, whatever a role's
  `[agent.env]` names.
- **Without a key on the server there is no gateway,** and a worker's harness
  runs with whatever sign-in its own machine has, as before.
- **Codex is not relayed yet.** A Codex step on a worker uses the machine's
  own sign-in.

## Configure Codex roles

Install Codex on each machine eligible to take these steps. For ChatGPT,
run `codex login` and `codex login status` as the user that runs the worker
service. For local execution use the engine user instead. Keep sign-in
files on that machine. Never copy them into the role, repository or server.

Run `foreman worker check-codex` there to check the app-server account and
list model IDs. Add `--model "$MODEL"` to check a single ID. This reads the
catalog without starting a turn. A listed model can still fail at run time
if the account has no remaining quota or permission to use it.

In project **Settings → Roles**, edit **Developer**. Choose **Codex** under
**Runs on**, then **Type a model id…** under **Model** and enter a listed ID.
Save. Choose a model explicitly when the project's default is for Claude.
The backend belongs to the role. Changing the project model alone does
not switch the backend. A workflow can use both programs.

For **Code Reviewer**, use the same steps on a trusted worker only.
The reviewer runs in a temporary checkout. Codex restricts writes and
network access there but can read the worker user's home, credentials
and other repositories. The form requires explicit acceptance of open
reads (ADR-0044). Use a dedicated machine or account with limited access.
The developer can execute commands and commit changes on the task branch.

From the server CLI, set `PROJECT` and `MODEL` to the project ID and the
worker's model ID. Run the reviewer command only if you accept open reads.

    foreman role use "$PROJECT" developer --backend codex --model "$MODEL"
    foreman role use "$PROJECT" code_reviewer --backend codex --model "$MODEL" --accept-open-reads
    foreman role list "$PROJECT"

Use `--workspace` in place of the project ID to set defaults for all
projects that inherit these roles. The command replaces any model ladder
with one model and keeps the prompt, tool policy and workflow. Set a
ladder in the form if needed. Review any backend-specific environment
or flags in the role before switching. To change back, use
`--backend claude_code` with a Claude model. Use `role reset` only if you
want to discard all local edits to that role. The next task loads the
saved definitions. Set `steps_run_on` to `worker` for worker execution.

Foreman pauses Codex steps on an explicit usage-limit refusal. It uses
a reported reset time when available. Check the worker account if no
reset was reported. Sign-in and unavailable-model errors call for a login
or a role update. Run `foreman worker check-codex` again on that machine.
Codex reports tokens without a dollar price. Dollar gates cannot bound
these runs. Use time limits and the account's own controls.

## Check Codex on a worker machine

From a Foreman checkout, run `codex login status` as the worker user and
confirm it reports ChatGPT if testing a subscription. Then run

    ./venv/bin/python scripts/smoke_codex_worker.py

This spends two real turns on the configured account. Pass `--model NAME`
to select a model. The worker starts Codex in a temporary workspace with
its workspace-write sandbox, checks a file edit, then resumes the thread
and checks that it can write an identifier given only in the first turn.
The workspace is removed. Codex may keep its normal session history.

The script checks completion and positive usage on both turns. Codex
reports a cumulative thread total. Foreman removes prior turns from each
run using the first current model call as its baseline. Codex
provides no dollar price. An in-memory server handles worker requests.
This check covers local worker execution and event delivery. Server
authentication, scheduling, database storage and git transport need
separate integration tests.

### Run a complete Codex task

Use a dedicated test account on a trusted machine. The developer role can
run commands, including Git commits. The test reviewer explicitly accepts
Codex's open reads (ADR-0044). Keep unrelated secrets off that machine.
This uses real quota for development and review, including any retries.

Set up a throwaway Postgres as in [Testing](../TESTING.md), set
`FOREMAN_LIVE_CODEX_MODEL` to a model available to the worker user, then run

    FOREMAN_REQUIRE_POSTGRES=1 ./venv/bin/python -m pytest -q tests/live_codex_worker.py

The file is outside default test discovery. Without a model it skips.
The test saves the developer through `role use` and the reviewer through
the dashboard form service in the disposable database. The engine runs the development workflow on a temporary
repository. A worker enrols, takes steps and exchanges Git bundles through
the application routes using an in-process HTTP client. The test checks the
merged file on the fixture's main branch, the task status, worker events,
session IDs and stored usage. It does not start a network listener or
exercise TLS.

## The repository travels as git bundles

Only the server talks to the forge (ADR-0047 section 6, FOR-202). A worker
holds no forge credential and runs no git server: what it needs comes from
the server, and what it commits goes to the server, as git bundles over the
worker protocol's own connection, under the step's credential.

- **The step names its commit.** With the step the server sends the commit
  it works on, the task's branch when its commits come back, the git identity
  commits are made with, and the context files the engine wrote into the
  checkout (`.foreman/`), which are not committed.
- **The worker fetches what it lacks.** It keeps one clone for each project
  (`repos/<project>.git`). It tells the server which commits it holds and
  gets a bundle of the rest: the whole history the first time, the new
  commits after.
- **A step on the task's branch** works in a checkout that stays between the
  task's steps (`work/<project>/<task>`), as the agent's session does. When
  the step ends, also when it failed, the worker sends the commits made on
  the branch. Uncommitted work stays in that checkout for the task's next
  step.
- **Conflicts with the default branch bring the commit the engine tried to
  merge.** A worker's clone holds only the commits sent for its steps and has
  no local default branch. When a develop step is handed a conflict against
  the default branch (from a refresh before develop or a conflict found at
  merge), the server packs the default branch at the exact commit it tried to
  merge alongside the task's branch; the worker stores it under
  `refs/foreman/base/<default_branch>` and adds a `worker_merge_target_note`
  message naming that ref so the developer merges that exact commit and the
  merge step sees the branch up to date (FOR-314).
- **Uncommitted work is carried when the branch moves.** A step that was
  stopped (a time limit, a person's Stop) leaves its uncommitted work in the
  checkout, and the server may merge the project's main branch into the
  task's before the next step. The worker sets the work aside (`git stash`),
  moves the checkout and puts the work back. Where both changed the same
  lines, the files are left with conflict markers, the step's prompt names
  them, and the work as it was stays in `git stash list` (FOR-213).
- **The server takes only commits that continue the branch** from where it
  has it, from the step that holds the branch, every object checked as it is
  read. It moves the task's own checkout forward to them, so the tests, the
  checks of what a step may touch, the merge and the push work on the
  server as they always did. A rewritten history is refused.
- **Commits the server did not take** (the step was stopped, the connection
  failed) stay on the worker and go with the task's next step. A completed
  step whose commits were not taken fails, and the server decides to run it
  again.
- **A sandboxed review, and a step outside the task's checkout,** work on a
  copy of the commit (`copies/<project>/<task>`), made for the step and
  removed with it. Nothing comes back from it, and the server refuses commits
  from such a step. The sandbox's policy is drawn around the worker's own
  paths: the step reads its copy and nothing else of that user's home.
- **When the server's branch moved** between two steps, the worker's checkout
  is moved forward to it. If the worker has commits on another history than
  the server's, the server's is taken and the worker's is kept under
  `refs/foreman/kept/`; with uncommitted changes as well, the step fails and
  says so.

## What is not built yet

- **Codex on Windows is untried.**
- **A sandboxed step cannot run on a Windows worker** (above).
- **A project's `worktree_setup_command` and `worktree_link_paths` do not
  run on a worker:** its checkout is the repository's files and nothing else.
- **A step's test database is on the server.** A project whose agents test
  against the Postgres Foreman starts for a step cannot reach it from
  another machine.
- **A task's checkout on the worker is not removed** when the task ends.
- **The server does not scan a bundle for secrets,** and blobs are not
  fetched on demand: a worker's clone holds the whole history.
- **Uncommitted work on the server's checkout does not travel** to a worker
  (a task moved to a worker mid-step), and a worker's does not travel back.
- **The merge runs on the server,** and so do a project's tests unless it
  sets `tests_run_on=worker`. A step's `worktree_setup_command` does not run
  before tests on a worker.
- **A worker's events are held in memory,** not on disk: a worker that is
  killed loses what it had not sent, and its step is lost with it.
- **There is no short-lived session token:** a worker polls with its
  credential.
- **The stop key and the Startup file are untried on a person's Windows
  desktop:** CI makes the shortcut and reads its key back, and nothing more.
  Windows gives a shortcut's key to the foreground program first, so a
  program that uses Ctrl+Alt+F12 itself keeps it.
- **The dashboard only shows workers.** Resources, in the
  workspace's left bar (`/dashboard/machines`, for an administrator; the same as
  `GET /api/v1/workers`) says what each does, what it offers and when it was
  last heard from. Adding, changing and removing one stay at the server's
  terminal. A worker's restarts are not recorded, so none are shown.
