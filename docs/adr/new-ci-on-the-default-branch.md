# ADR-XXXX: Foreman reads what CI said of the default branch, beside the engine, and tells a person when it failed

- Status: accepted
- Date: 2027-01-02
- Decided by: the owner, in the task FOR-382 (what is read, that it needs no token for a public repository, that the
  engine never waits, that it is on by default); the rest is the developer's, and the owner may change it
- Amends: [ADR-0017](ADR-0017-host-level-settings-are-operator-only.md) (`ci_token_env` is host-level),
  [ADR-0032](ADR-0032-the-backend-is-built-in-layers.md) (a package `forge` among the parts)
- Before: [releases and deployment](../proposals/2026-12-24-releases-and-deployment.md), which plans a connection to a
  forge and is not decided

## Context

Merges rest on Foreman's own test step (ADR-0018, ADR-0054). From 2026-12-09 to at least 2026-12-23 CI failed on every push to
Foreman's own default branch, and nobody was told. The proposal for releases plans a connection to a forge that starts
pipelines and reads them. That waits for the owner. Noticing a red default branch does not have to.

## Decision

### 1. Reading is a part of its own: `foreman/forge`

`forge` knows how a forge is asked and nothing of projects, tasks or the database. `read_address` turns a remote's
address into a repository or a sentence that says why it cannot be read. `CiReader` is what is asked, in two calls: the
runs of CI for the pushes to a branch, and the failed jobs of a run. `GitHub` is the one reader there is. Each call
is one request, and every way to fail is a `ForgeError` with a kind and a sentence of Foreman's own, which never quotes the
answer or the request.

GitLab is a second reader. The connection of the proposal is a third thing, which writes: it may use these readers and take
over where the token's name comes from, and nothing outside `forge` and `engine/ci_source.py` changes for it.

### 2. A thread beside the engine, with a store of its own

`CiWatch` (`foreman/engine/ci_watch.py`) is started by a project's resident engine after it took the project, and ended with
it. The engine calls nothing in it and reads nothing from it. An error in it is logged and looked at again. A stop waits
one second for it at most, and a request under way ends with the process.

Inside the engine's own pass it would have delayed every task by what a forge takes, and a pass may last for hours, so it
would also have read too seldom. A process or a service of its own would have been one more thing to install and to watch
for a server that already has one engine for each project.

It holds no transaction while it asks.

### 3. What was pushed is known from git, and a forge is asked only for a result that is missing

The commit the remote has is the remote-tracking ref of the project's own repository. A push from that repository moves it,
and so does a fetch. Foreman does not fetch for this: it would need the host's git credentials for a remote it otherwise
only pushes to. The price is that a push from another clone is not seen until somebody fetches.

Each commit seen there is a row of `ci_commits` with a state: `waiting`, `passed`, `failed` or `none`. A forge is asked while
one waits. The last three are final, so a project at rest asks nothing. `none` says that CI gave no result (it did not run, was
cancelled, or had not ended a day later), and it is never shown as a pass. A word this version does not know is `none` too.
A job that is run again at the forge after its result was read is therefore seen only when a later push is read.

### 4. One allowance for the server, counted in the database

GitHub counts requests without a token by address, so all projects and all engines of a server share 60. Each request is
counted in `forge_requests` before it is sent, under a lock on its row of `forge_allowances`, and no more than 50 are sent in
any hour. With a token the count is that token's. What GitHub itself says about its limit (`X-RateLimit-*`,
`Retry-After`) closes the allowance until the time it names.

### 5. The token is an environment variable's name

`ci_token_env` names a variable of the server's environment, as a notification's `--secret-env` does. The value is read
when a request is made and goes into the reader only. The setting is host-level (ADR-0017), since it says which of the
server's secrets leaves it, and a name that is the database's address or looks like a token is refused without being
repeated. The variable is taken out of the environment of every process that runs an agent's code, whichever project's
agent it is, since one engine's environment may hold the tokens of all.

### 6. A failure is told once, and waits until a pass or a person ends it

`ci.failed`, `ci.passed_again` and `ci.put_aside` are events of the project. A failure raises one
`engine.attention_needed` with the trigger `ci_failed`, and is a line of kind `ci_failed` in Needs you. A pass on that commit
or a later one ends it. A person (a member of the project, not an agent and not the manager) may put it aside up to the
commit they saw.

Reading that fails for an hour raises one with the trigger `ci_unread`. A repository that is not there for a reader without a
token, and that was never read, is the ordinary private repository. The settings say that, and nobody is told, or every
server with a private project would get a notice it did not ask for.

The watcher sends its own notices, since the engine sends only between its passes. Two senders may now meet, so a
delivery is claimed in the database before it is sent (`claim_notification_delivery`).

### 7. CI is not evidence

What is read here proves nothing for a task: it is in no ledger of facts, no guard reads it, and no merge waits for it. Whether
CI's word should count is the proposal's question.

## Consequences

- A red default branch is told within minutes of CI's end, for a public repository with no configuration at all.
- A server with many busy projects and no token reads later, not wrongly: a commit that could not be asked about waits
  and is said to have no result yet.
- Migration 89 adds `ci_commits`, `ci_readings`, `forge_allowances` and `forge_requests`. An engine of the version before
  ignores them.
- A forge's API may change. An answer that cannot be understood is reported as that after an hour and is never a pass.
