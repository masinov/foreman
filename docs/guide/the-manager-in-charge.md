# The manager in charge

The manager proposes changes and a person confirms each one. An owner of a project or an administrator can put it
in charge of the project instead: for a goal, for the sprints they name, until a time, and up to what the project may
spend in a day. It then decides some things at once, and asks for the rest. Foreman holds it to that, whatever the
manager was told ([why it is built so](../adr/ADR-0067-manager-in-charge.md)).

## Putting it in charge

```bash
foreman manager charge <project> --goal "Ship the importer." \
  --sprint <sprint-id> --sprint <another> --until finished --daily-limit 40
```

- `--goal` is for the manager to read, in your words. Foreman cannot judge a sentence, so it does not limit anything.
- `--sprint` is what limits it: a task outside these sprints is not its to decide about. Give it once for each. `foreman
  sprint list <project>` has the ids.
- `--until` is a time on the server's clock (`2027-01-31T18:00`), or `finished`: when every task of those sprints is done
  or cancelled.
- `--daily-limit` is in dollars, for the whole project.

One is in charge of a project at a time, and a member, a script's token and the manager itself are refused.

`foreman manager show <project>` says who put it in charge, of what and until when, what was spent today, and what it
decided and why. `foreman manager change <project>` takes the same options as `charge`, each on its own; the sprints you
name replace the ones it has.

## Ending it

```bash
foreman manager end <project> --reason "I am back."
```

It ends there and then: whatever the manager proposes afterwards waits for a person, and nothing is applied under it
any more. What it decided stays as it is, and a step that runs goes on.

It also ends by itself, and `foreman manager show` says why:

- at its time, or when every task of its sprints is done or cancelled;
- when the person who gave it is no longer an owner of the project or an administrator, or is disabled. To go on,
  somebody who is one puts the manager in charge again.

## What it decides alone, and what it asks

| It decides | It asks a person |
|---|---|
| The order: a task's priority and what it waits for | Anything else about a task: its title, description, criteria |
| Blocking, unblocking and sending back a task of its sprints | Cancelling, reopening, marking done by hand, approving a gate |
| | Letting a task go on that is blocked because a check failed: its commits reached the default branch before the merge, its branch or working copy is wrong, a step changed files its role may not, or Foreman could not check its commits |
| An agent's question about how the work is done | One about what the product does |
| Accepting and declining findings, and planning the fix into one of its sprints | Accepting other filed work, and adding work to a sprint |
| Filing a task in the backlog, where it waits for you | |
| Starting one of its sprints; finishing one whose work is done, to start the next | Making or editing a sprint, taking work out of one, closing the last one |

- **A proposal is applied whole or waits whole.** With one operation in it that asks, nothing of it is applied. The
  proposal says which operation that was and why, to the manager and on its card, and you confirm or decline it.
- **The third time waits.** When it has answered, unblocked or sent back the same task at the same step twice and no new
  commit came of it, the third is yours.
- **What nobody has decided waits:** a kind of change added to Foreman later asks a person until somebody says otherwise.
- Merges go on as the project's own settings say, with or without it.
- Settings, people, workflows, waivers, tokens and deleting are refused to it, as always.

## The day's limit

What the project's steps and the manager's own turns have cost since midnight, on the server's clock. At the limit:

- no new step starts, and one that runs finishes;
- the project's page, its sprint's and `foreman engine status` say so, with the amounts;
- you get one notice, through the channels you chose for the project.

Work goes on by itself the next day. To go on sooner, raise it: `foreman manager change <project> --daily-limit 60`.
Without the manager in charge there is no limit for a day; the limits per task and per sprint hold either way.

What a `claude` in your own terminal costs is not known to Foreman, and is not counted.

## Reading what it did

Everything it decided is under its own name, `Manager`, for the person who put it in charge, with its reason:

- **Activity**, of the project and of a sprint. Choose the manager under who did it to see that alone.
- **A task's Timeline**, and `foreman task timeline <task>`, which also name the mandate.
- **`foreman manager show <project> --limit 100`**: every decision under the mandate, newest first.

## From a terminal

```bash
foreman manager shell <project>      # then start `claude` in it
```

It starts a shell marked as the project's manager session. A `claude` in it can read everything and propose
(`foreman proposal create`), is refused every other change, and works under the same mandate, with the same records, as
the manager in the dashboard. `exit` leaves it. `foreman manager shell <project> --print` prints the line that marks a
shell you already have.

It works on the server, and from any machine where you are signed in (`foreman login`). On a copy of the database it
starts nobody.
