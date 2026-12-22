# ADR-0058: An Engine Runs One Version, And Restarts Itself Onto The Next

- Status: accepted
- Date: 2026-12-22
- Amends: ADR-0011 (the resident engine)

## Context

Foreman develops Foreman. A merge brings the checkout the engines run from to
the merge commit (ADR-0031), so the files change under every running engine
and the dashboard, of every project. Python code was read once, but the shipped
roles and workflows were read again at each task: twice (9 and 15 December
2026) a merge added something the running code did not know, and every engine
crashed reading it. The second time nobody was there and the work stood still
for a week.

## Decision

1. **A process runs one version.** The shipped definitions are read with the
   code, as the process starts (`foreman.data`), never again from disk. This
   holds for the engine, the dashboard and the command line.
2. **An engine moves to newer code by itself, between tasks.** `foreman serve`
   notices that the package's folder at the checkout's commit is another one
   (documents and tests do not count; files that are not the commit's do not
   either). It starts no other task, lets those that run end, releases the
   project and starts again in the same process id. A command sent to it
   meanwhile, a shutdown included, is obeyed by the engine that goes on.
3. **Only code that would start is started.** The engine first asks the new
   code: `foreman serve <project> --check` checks the database's layout and the
   project's roles and workflows, and starts nothing. While that refuses, the
   engine goes on with the code it has, asks again each minute, and says so
   once as an attention event (`new_code_refused`).
4. **A migration stays a person's.** The engine never migrates the database:
   the check refuses until `foreman db migrate` is run, and then passes.

## Consequences

- A merge no longer needs somebody to restart the engine, and a broken merge
  does not stop it.
- A restart forgets the waits for a spent usage window, as every restart does:
  one refused call each.
- With several places, a place that empties stays empty until the others end.
- An engine started with `--once`, `foreman run`, and an installed Foreman (no
  git checkout) do not watch for newer code.
- The dashboard keeps its version until it is restarted by hand.
- The restarted engine uses the packages installed at that moment: a merge
  that needs a new one is refused by the check until it is installed.
