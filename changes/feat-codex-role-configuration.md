# Choose Codex for development and review

- Select Codex and its model in Settings → Roles or with `foreman role use`. Sandboxed Codex roles require explicit acceptance of open reads.
- Check sign-in and list the worker's models with `foreman worker check-codex`. Inspect the saved choices with `foreman role list`.
- Codex now reports sessions early for retries and passes usage limits and known reset times to Foreman's quota handling.
