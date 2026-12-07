# Resources: what tasks share

A resource is anything outside a task's working copy that a step uses and
that is not unlimited: a device or a screen an application is driven
through, a licence, a test environment, a database, a fixed port, a GPU, a
cluster's queue, an API with a rate limit, a deployment target
(ADR-0051 decision 9; the proposal's section 9,
`docs/proposals/2026-12-07-several-tasks-at-once.md`). Foreman keeps one
registry of them.

**What works today, and what does not.** Resources are recorded, listed with
their number and who holds them, and removed (FOR-248). Nothing takes a
resource yet: no step waits for one and the holders are always none. A
workflow step that declares what it needs, and the engine holding it for
the step, is the next task (R2); an agent holding one for a command is R3.

## What a resource says

- **Its name**: lower-case letters, digits, `.`, `_` and `-`.
- **Where it lives**:
  - **the server**: shared by the projects that name it; host-level
    (ADR-0017);
  - **a project**: that project's own;
  - **a worker**: its machine's (a screen, a GPU); it goes when the worker is
    revoked.
- **Who decides its use**:

  | Who decides | Given with | Meaning |
  |---|---|---|
  | nobody | (neither option) | recorded only; any number of steps use it |
  | Foreman | `--holders N` | at most N holders at once (1 is exclusive) |
  | a manager outside | `--manager NAME` | a cluster's scheduler decides; Foreman counts nothing |

- **A description**, **where it is** (`--where`: an address, a bucket's
  name), and **where its secret is kept** (`--secret-ref`): a reference with
  a scheme, such as `env:STAGING_TOKEN`, `file:/etc/foreman/staging.key` or
  `vault:kv/staging`. The secret itself is never recorded; a value with no
  scheme is refused.

A server's resource has a name no project or worker resource uses, so a
name a step asks for means one thing. Two workers may each have a `gpu`.

## Who may change what

- **The server's and a worker's resources** are host-level (ADR-0017): they
  are changed only at the server's terminal, with `foreman resource` (and
  `foreman worker add|change --resource`). Signed in (`foreman login`), the
  person must be an administrator. No API route changes them.
- **A project's own resources** are changed by an owner of the project (or
  an administrator).
- **Which of the server's resources a project uses** is named by an owner of
  the project: `foreman resource use <name> --project <project>`, and
  `--off` to stop. A project cannot remove a server's resource:
  `foreman resource remove <name> --project <project>` on one is refused, and
  says how to stop using it.
- A resource something holds now is not removed until it is given back.

## Commands

```bash
# The server's: a staging environment one step at a time, a cluster, a bucket recorded only
foreman resource add staging --holders 1 --description "The staging environment" \
    --where https://staging.example --secret-ref env:STAGING_TOKEN
foreman resource add hpc --manager "slurm at hpc-1"
foreman resource use staging --project alpha        # alpha's steps may use it
foreman resource use staging --project alpha --off  # no longer

# A project's own
foreman resource add test-db --project alpha --holders 2

# A worker's machine: when it is added, or later
foreman worker add box --resource screen=1 --resource gpu=2
foreman worker change box --resource gpu=4 --drop-resource screen

# Reading: everything, the server's, a project's (its own and the server's it uses), a worker's
foreman resource list [--server | --project P | --worker W] [--json]
foreman resource show <name> [--project P | --worker W] [--json]
foreman resource remove <name> [--project P | --worker W]
```

`foreman resource list` prints one line a resource: its name, where it
lives, who decides its use, its number and who holds it now, and for the
server's the projects that use it. `foreman worker list` adds each worker's
resources.

## Over the API

The API and the CLI read the same service (`foreman/services/resources.py`):

- `GET /api/v1/resources`: the whole registry; an administrator's.
- `GET /api/v1/projects/{project}/resources`: the project's own (`resources`)
  and the server's it uses (`uses`), for the project's people. A server's
  resource read here does not say which other projects use it, and a hold by
  another project's task is shown without naming it.
- `GET /api/v1/projects/{project}/resources/{name}`: one of them.

## Where it is kept

The tables `resources` and `project_resources` (schema version 60). A hold
is a lease in `leases`, with `resource_type = 'resource'` and the resource's
id, as the engine lock and the task leases are: active and not expired is a
holder. An agent's session login reads the registry and never changes it.
