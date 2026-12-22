# The test step has a test Postgres, and agy's own reset time is kept

- In a project with `agent_test_postgres`, the test step on the server now runs
  against a throwaway Postgres container of its own, as the agents' steps do.
  Before, it skipped every database test unless the engine had been started
  with `FOREMAN_TEST_POSTGRES_URL` (FOR-F215). An engine started with that
  variable goes on using the server it names.
- When agy says "Resets in 3h1m0s" and `agy usage` does not show the window as
  spent, the engine waits until that time instead of trying every 15 minutes
  (FOR-F225).
