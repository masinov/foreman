# CI on the default branch

A merge rests on Foreman's own test step, so CI can fail on the default branch and no task notices. Foreman therefore
reads what CI said of each commit it sees pushed there, and tells a person when it failed
([why it is built so](../adr/ADR-0068-ci-on-the-default-branch.md)). It reads and nothing else: it starts no run, and no merge
waits for CI.

## When it is read

For a project whose repository has a remote at github.com. It is on by default, and needs nothing more for a public
repository. `foreman config <project>` and the project's settings (Repository, "CI of that branch") say in a sentence
what CI says now, or why it is not read:

| Said | What it means |
|---|---|
| CI passed on main at 1a2b3c4. | Every workflow the push started passed or had nothing to do, on the very commit the remote has |
| CI failed on main at 1a2b3c4: "tests". | At least one job failed |
| CI has no result yet for 1a2b3c4 | It runs, or has not been asked about yet |
| CI gave no result for 1a2b3c4 | It did not run, was cancelled, or had not ended a day later. That is not a pass |
| CI of main is not read: ... | The repository has no remote, its remote is not at github.com (GitLab, for example), or it is switched off |
| CI of main could not be read for 1a2b3c4: ... | GitHub did not answer, or does not show this repository without a token |

The remote is the one merges are pushed to (`merge_push_remote`), else the one the default branch follows, else `origin`,
else the only one there is. The repository is read from its address. A login in that address is never used or shown.

The engine reads it, so it is read while `foreman serve` runs for the project. `foreman run` and `foreman serve --once` do
not, and neither does anything that works on a copy of the database.

## What a person sees

When CI failed on a commit:

- one notice goes to the project's destinations. It names the commit, the tasks merged with it, the jobs that failed and the
  address of the first, and since which commit CI has failed if that was not the first;
- the failure stands in **Needs you**, in the project and on the home page, until CI passes on that commit or on a later
  one, or until a person puts it aside. The project's own box says "CI on main" beside it;
- Activity has the failure, and later the pass that ended it, or who put it aside and why.

Each commit that fails is told once. If several runs started for a commit, they are waited for, so the notice has all the
jobs that failed; after an hour it goes out with what failed until then.

```bash
foreman ci show <project> [--limit N] [--json]                      # what CI says, what waits, and the last commits
foreman ci aside <project> [--commit <sha>] [--reason "known, FOR-12"]   # it no longer waits for anybody
```

Any member of the project may put a failure aside; the manager and an agent may not. It stays on record. A later commit
that fails waits again. `--commit` is the last failure you saw: one that came after it still waits. The button in
the dashboard sends it by itself.

The name of a job is text from outside. It is shown in quotes, on one line and cut at 120 characters, and the addresses
beside it are Foreman's own, made from the repository's address and the numbers GitHub gave.

## How often GitHub is asked

Only while a commit that was pushed has no final result. When every one has, nothing is asked until the next push. To see
a push nobody is asked: git knows which commit the remote has (see [what it does not see](#what-it-does-not-see)).

| | Without a token | With a token |
|---|---|---|
| After a push | after 1 minute | after 1 minute |
| In the first half hour | every 2 minutes | every 30 seconds |
| Until three hours | every 5 minutes | every 2 minutes |
| After that, until a day | every 15 minutes | every 15 minutes |
| At most in an hour, **for all projects of the server together** | 50 requests | 1000 requests for each variable a token is in |

GitHub allows 60 requests an hour to one address without a token, and 5,000 with one. Foreman stays below it because other
programs on the server use the same 60. When GitHub says that no more are allowed until some time, none is sent before it.
One look is one request, and one more for each run that failed, for the names of its jobs.

No engine waits for it. A look runs beside the engine, and GitHub is given ten seconds of silence and thirty seconds for an
answer. When it does not answer, or answers something that cannot be understood, Foreman asks again after 1, 2, 4 and 8
minutes and then every 15. When that has gone on for an hour a person gets one notice, and no other until it has been read
again. A token that is refused, or a repository that has moved, is then tried once an hour. A repository that GitHub says is not there, for a project without a token that was never read, is most likely a
private one: the settings say so, nobody is told, and it is tried twice a day.

## What is sent

A `GET` for the repository's latest runs on that branch, and one for the jobs of a run that failed. The request holds the
repository's address and the branch's name, the client's name (`foreman`), the version of the API, and the token where the
project names one. There is nothing in it about the project, its tasks or its people. A redirect is not followed, so a token
goes to `api.github.com` alone.

## A private repository: naming a token

1. At GitHub make a fine-grained token for that repository alone, with the permission "Actions: read" and no other.
2. Put it in the environment of the server's engines under a name of your own. Where they run as services that is
   `~/.config/foreman/server.env` ([the environment file](running-the-server-as-services.md#the-environment-file)):

       SHOP_FORGE_TOKEN=...

   and start them again: `systemctl --user restart 'foreman-engine@*.service'`.
3. Give the project the **name** of that variable, on the server's machine:

   ```bash
   foreman config <project> --set ci_token_env=SHOP_FORGE_TOKEN
   ```

Only the name is stored. Foreman reads the token when it asks and writes it nowhere, and a value that looks like a token is
refused as a name. The variable is kept from the agents' steps, the tests and every other command Foreman runs for a task,
in every project of the server, unless a project passes it to its agents by name (`agent_env_passthrough`). The setting is changed at the server's terminal only, since it says which of the server's
secrets leaves it. `foreman config <project> --set ci_token_env=` takes it away.

A public repository may have a token too, to be asked about more often.

## Switching it off

In the project's settings choose "Not read" for "CI of that branch", or:

```bash
foreman config <project> --set read_ci=false
```

From the next look nothing is asked, and a failure that waited no longer shows in Needs you. What was read stays on record. With
`read_ci=true` it goes on.

## What it does not see

- **A push from another clone**, until this server's repository fetches. Foreman knows a push by what its own repository
  last saw of the remote, which a push from it and every `git fetch` bring up to date.
- **Runs that no push started**: a schedule, a start by hand, a pull request.
- **Jobs run again at GitHub after the result was read.** Nothing is asked then, so a failure whose jobs pass the second
  time is ended by the next pushed commit that is read, or by a person who puts it aside.
- **Pushes made while no engine ran**, except the last: each look sees the commit the remote has then.
