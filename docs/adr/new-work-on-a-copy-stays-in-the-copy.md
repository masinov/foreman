# ADR-XXXX: What Is Done On A Copy Of The Database Stays In The Copy

- Status: accepted (the task asked for one guard where a repository is written
  rather than one for each button; how it is built is the developer's, FOR-416)
- Date: 2026-12-29
- Builds on: ADR-0032 (layers), ADR-0047 (the database)

## Context

A copy of the database (a review's, or the one `scripts/review_screenshots.py`
makes) keeps each project's repository path and settings, because reviews read
diffs and files through them. FOR-411 refused engines and workers on a copy.
What a dashboard does in its own process still reached the real repository:
starting a sprint committed to the real default branch and pushed, cancelling a
task removed its real worktree, and the manager's chat started an agent in the
real checkout (FOR-F513). The agents of this project open such previews in
almost every task.

## Decision

1. **A request of the API and a command of the command line are each one piece of
   work** (`foreman/domain/on_a_copy.py`). It is on a copy when a store opened in
   it is, or when the dashboard serves one.
2. **The guard is where a repository is written and where a program is started**,
   not at the button. Code that does either calls `refuse_on_a_copy()` first, and
   git passes `git_on_a_copy` in `run_clean`: what is known to read runs, without
   writing the index in passing, and anything else is refused. In a piece of work
   on a copy both raise `DatabaseCopyError`; anywhere else they do nothing.
3. **What was refused is refused as a whole.** The guard notes the refusal on the
   piece of work. The API answers 409 `database_copy` with one sentence, and a
   command exits with 1 and the same sentence, also when the code between caught
   the error and went on.
4. **Nothing of a refused piece of work is kept in the copy.** The guard is
   reached after the first writes, so on a copy a store holds everything a piece
   of work writes in one transaction (`PostgresConnection.hold_together`), its own
   transactions as savepoints inside it, and commits when it closes, or not.
5. **Two tests keep it so.** One sends every request that can change something to
   a copy and then to the live database, and compares the real repository, its
   worktrees and its remote file by file; a new route fails it until it has a
   request the live database takes. The other reads the code: a function that
   writes a file or starts a program without asking first fails it until it
   asks, or says why it need not.

## Consequences

- A new writer or starter calls `refuse_on_a_copy()`, or runs git through
  `run_clean`. A git command that only reads and is not listed is added to
  `_READS` in `on_a_copy.py`; until then it is refused on a copy, never run.
- An answer that streams must be refused before it begins (`routers/meta.py`).
- A store opened while another of the same request holds its writes would wait for
  it, on a copy alone. No request does that today; the first test would fail.
- On the live database no middleware is added and no transaction is held. A
  command asks once for each database it opens whether it is a copy.
- An engine refuses a copy before any of this, with its own sentence (FOR-411).

## Considered

- **A check in each route or service.** The next button added would not have it.
- **Emptying the repository paths in the copy.** Reviews read changes, files and
  commits through them.
- **A read-only mount or user for the preview's process.** It would cover the
  dashboard and not the command line on the same copy, needs rights a preview does
  not have on every machine, and would fail half-way through a change.
- **Running the guard's checks before each change instead of rolling back.** Each
  service would have to know beforehand what it is going to touch.
