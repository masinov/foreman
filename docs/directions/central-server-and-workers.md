# One central Foreman server, with workers on other machines

- Date: 2026-11-18
- Moved from the hand-written `docs/sprints/backlog.md` on 2026-11-26 (FOR-70). The words below are as they were written; only a reference to another section is now a link. On 2026-12-03 the owner's own examples (a product and their machines) were taken out of this file, here and in the quotes below, because the repository is public.

**One central Foreman server, with workers on other machines.**
- A worker program on each machine connects out to the server, keeps a
  clone per project and a working copy per task, and runs agent and test
  steps there. It streams events back and pushes the task's branch.
- A project or step names a machine, or states requirements such as OS
  and installed software. A task stays on the machine that holds its
  agent session.
- The setting is multi-user and multi-project, and identity is needed.
- First case: work that can only be done on a Windows machine.

## 2026-12-01 (the owner)

> Good. Go with it, but we will pause before Phase 3 because I think I want
> multitenancy and server based consumption of the service first. I need to
> solve some problems that can only be solved from windows [...] so the sprint
> level workflow can wait.

## 2026-12-02 (the owner)

On Claude's plan to survey the tools before the central server's ADR (runners
such as GitHub's and GitLab's for work on other machines; OAuth or a built-in
sign-in):

> "We have a gitlab runner at work that we use. Ideally, if you are thinking of
> using a CI/CD runner, it would be appropriate that users/admins could
> configure foreman to point to an existing runner. Good on oauth."

- If work runs through a CI/CD runner, Foreman points at a runner the users or
  admins already have, set in its configuration; it does not bring its own.
- Sign-in is through OAuth.

## 2026-12-03 (the owner)

After the survey (`docs/proposals/2026-12-03-central-server-and-workers-survey.md`),
answering its questions (the parts about the owner's own machines are left
out, since this repository is public):

> "No, one server per company was my idea. Postgres okay. [...] API key for
> credentials."

- **One Foreman server per company.** One server never hosts two companies.
- **Postgres** is the database.
- **Model credentials are API keys.**

Later the same day, after Claude's draft named GitLab as the sign-in provider
and asked which provider the company uses:

> "DId we not agree that you would build a sign in? I am not following what
> you are talking about. I am not going to get the project blocked until i set
> up all the bureaucracy to enable authentication with google. Oauth is a
> protocol, not something we need to depend on anyone for. Single machine can
> use postgres too, not a problem. But should clients also install postgres
> and set up a postgres database? That i dont see."

- **Foreman builds its own sign-in** (as decided on 2026-11-19 in
  `the-manager-and-people.md`), and OAuth is the protocol of its own tokens. No
  outside identity provider is needed to start.
- **Postgres on a single machine too.** Nobody installing Foreman should have
  to set up a Postgres database by hand.

On Claude's proposal that Foreman bring its own Postgres in a container:

> "I agree with the postgres suggestions. Container is acceptable yes. I'd keep
> both options: container or pointed to existing database."

- **Both options stay:** Foreman starts its own Postgres in a container, or it
  is pointed at an existing database.

On the repository being public:

> "We are developing a public product."

- **No company's own machines, addresses or examples go into the repository's
  documents.** Examples the owner gives are references for Claude, not text for
  the documentation.

## 2026-12-03 (the owner)

Asked how a review's Postgres login should be kept from other databases on a
server (FOR-175, the review's copy of the database), the owner answered:

> "Use docker for postgres for the time being."

- **The Postgres an agent's step tests against, and a review's copy of the
  database, are in a container Foreman starts with Docker (or Podman)**, never on
  a server named in the configuration and never on the server Foreman runs on.
  This is for the time being. See `docs/TESTING.md`, "A Postgres for an agent's
  steps" (FOR-178), and `foreman/store/postgres_container.py`.

## 2026-12-05 (the owner)

After the people and roles of ADR-0050 were built:

> Ok. Say i am on my computer now and I want to code through foreman's
> central server. I need the harness (claude code in this case) to operate in
> my computer since it needs to use windows programs. How do I do it?

Claude answered (2026-12-05) that it could not be done yet: every agent's step
ran on the server, and steps 4 to 6 of ADR-0047's build order were not built
(the worker protocol, repositories and secrets, a worker on another machine).
The owner:

> Push after every slice please. Go forward with the worker protocol.

The protocol, with the worker on the server's own machine, is FOR-200
(`docs/guide/workers.md`). The owner's own computer is reached after the
repository travels to the worker and model keys stay on the server.

Claude then said (2026-12-05) that a worker on another machine could reach its
models in one of two ways: through a gateway on the server that holds the key
(ADR-0047 section 7), or with a Claude Code login on the worker's own machine.
The owner:

> I don't get the gateway "login there" split. Can you explain?

and, after the explanation:

> Build the gateway.

The gateway is FOR-201. Claude named the repository's transport as the next
task (ADR-0047 section 6), and the owner (2026-12-05):

> Go with the next task.

It is FOR-202 (`docs/guide/workers.md`, "The repository travels as git
bundles").

The owner ran a worker in WSL against a demo project (2026-12-05). Its review
step stopped because the sandbox's programs were not installed there, and the
owner:

> If those two packages, bubblewrap and socat, are necessary for foreman, they should be installed with it without me having to do it specifically manually if possible.

They are system packages, which installing a Python package cannot bring.
`foreman worker enrol` now checks the machine and installs them with its
package manager after asking, and `foreman worker setup` does it at any time
(FOR-203).

Claude reported that the server's own machine had no such command, and the
owner (2026-12-05):

> "The server's own machine need sthe same two programs when a review runs there" i dont get what you mean. Did we not agree to have the programs install with foreman?

`foreman db setup`, the command that sets a server up, now ends with the same
check and install (FOR-204).

The worker ran in WSL on the owner's computer against a demo project: develop
and review on the worker, tests on the server. The owner (2026-12-05):

> Go on with the Windows worker

It is FOR-205 (`docs/guide/workers.md`, "A worker on Windows").

A whole task then ran with the worker on the owner's Windows computer
(develop on the worker, tests and review on the server). Claude named the
next task, a project's tests on a worker, and the owner (2026-12-05):

> Task cancelled. Go.

It is FOR-206 (`docs/guide/workers.md`, "Tests on a worker").

After a restart of the owner's computer the worker had to be started by hand
again, and the owner (2026-12-05):

> I restarted my PC for unrelated reasons. How do I get it working on our project again? Would there be any possible way to run the workers without having to open powershell every time and subscribe and launch, perhaps directly through the app, or is that impossible given that foreman lives on a repo and not systemwide?

Claude proposed a command that starts the worker at login, and the owner
(2026-12-05):

> I see that command being useful for machines dedicated exclusively to run foreman. For machines shared with devs it may be problematic. Imagine the agent is executing commands on windows and i want to stop it, and i only have this machine and don't have direct access to the server. Every time i restarted the computer the worker would resume and it's activity could even make it harder for me to access the foreman server through the app and stop it. Don't you think? I do like the idea though, but not by default.

Claude proposed a stop at the machine that holds across restarts, with
starting at login opt-in, and the owner (2026-12-05):

> Go ahead, implement it.

It is FOR-207 (`docs/guide/workers.md`, "Stopping a worker at its machine"
and "Starting a worker at login").

On a project whose worker is a Windows machine, reviews ran on the server,
which has none of the project's toolchain: each approved in seconds without
building or running anything. Claude proposed running the review on the
worker's machine, saying "It does mean the review runs without a sandbox,
since Windows has none", and the owner (2026-12-05):

> Go

It is FOR-210 (`docs/guide/workers.md`, "A worker on Windows"): the project
and the worker's owner each have to allow it.

The link between the owner's network and the server dropped while a step ran
on the worker; the step was lost and the task blocked, and unblocking it
started the task over from develop. The owner (2026-12-06):

> I lost connection to the server because the vpn fell down. Can you check if something broke? Also, how do we handle these disconnections?

Claude proposed three changes: run a lost step again a few times and block
only if it keeps happening; a longer lease for unreliable links, as a project
setting; and resuming a blocked task at the lost step instead of from develop.
The owner (2026-12-06):

> Go. Build them all-

It is FOR-212 (`docs/guide/workers.md`, "When the link to a worker drops").
