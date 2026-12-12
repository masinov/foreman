# Check real Codex worker edits and session resume

- Run `./venv/bin/python scripts/smoke_codex_worker.py` on a signed-in worker to check two sandboxed turns and reported token usage.
- The check uses the worker's account and a temporary directory, without contacting a Foreman server.
