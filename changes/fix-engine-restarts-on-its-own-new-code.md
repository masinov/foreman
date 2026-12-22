# An engine survives a merge that changes Foreman, and restarts itself onto it

- A running engine or dashboard keeps the shipped roles and workflows it
  started with. Before, a merge that changed them could crash every engine of
  the machine (FOR-F211).
- `foreman serve` notices newer code in its checkout, lets the running tasks
  end, and starts again by itself in the same process.
- When the new code would not start (the database waits for `foreman db
  migrate`, or the code is broken), the engine goes on with what it has and
  raises an attention notice that says why.
- New: `foreman serve <project> --check` says whether the engine would start.
