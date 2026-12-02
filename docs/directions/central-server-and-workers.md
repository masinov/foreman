# One central Foreman server, with workers on other machines

- Date: 2026-11-18
- Moved from the hand-written `docs/sprints/backlog.md` on 2026-11-26 (FOR-70). The words below are as they were written; only a reference to another section is now a link.

**One central Foreman server, with workers on other machines.**
- A worker program on each machine connects out to the server, keeps a
  clone per project and a working copy per task, and runs agent and test
  steps there. It streams events back and pushes the task's branch.
- A project or step names a machine, or states requirements such as OS
  and installed software. A task stays on the machine that holds its
  agent session.
- The setting is multi-user and multi-project, and identity is needed.
- First case: a DesktopApp MCP server developed on a Windows machine.

## 2026-12-01 (the owner)

> Good. Go with it, but we will pause before Phase 3 because I think I want
> multitenancy and server based consumption of the service first. I need to
> solve some problems that can only be solved from windows (DesktopApp plugin
> implementation) so the sprint level workflow can wait.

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
