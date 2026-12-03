# ADR accepted: one Foreman server per company, Postgres, its own sign-in, and workers that connect out

- `docs/adr/ADR-0047-central-server-and-workers.md` sets out the central server. It serves one company. Postgres is the only database: only the server has one, and nobody sets it up by hand: Foreman points at an existing Postgres or starts its own in a container. People sign in with Foreman's own accounts, and OAuth 2 is the protocol of Foreman's own tokens (the CLI's device code, personal tokens), and every action records who did it and for whom.
- The server keeps the engine, and workers run steps. Workers connect out over a small protocol of Foreman's own, copied from the CI runners: enrol, poll, acquire under a lease, renew, send events, finish. A task stays on its worker. An existing CI runner can run bounded steps under an unprivileged entry of Foreman's own.
- Only the server talks to the forge and holds the model keys. Workers send commits as bundles and reach models through a gateway on the server.
- The survey behind it is `docs/proposals/2026-12-03-central-server-and-workers-survey.md`. The owner's answers of 2026-12-03 are in the central-server direction.
