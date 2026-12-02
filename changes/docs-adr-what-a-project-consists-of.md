# ADR proposed: a system is capabilities and rules that its files serve, and the work is a tree of goals

- `docs/adr/new-what-a-project-consists-of.md` (proposed) gives the owner's model of 2026-12-02 its records: a system above the project, capabilities, rules and functions on one side, goals and tasks on the other, with revisions, and rename, split, merge and retire as operations.
- The two sides meet in two ways. A goal or task declares a change to a capability or rule, which is a product decision and is decided before the work starts. Everything else is placed by the files a merge or a finding touches, through their functions.
- A task's parent, when it has one, is a goal. A fix goes under the goal of the task that let the defect in while that goal is open. A defect does not write a rule.
- Goals close under a policy (`goal_closing`: the manager by default). Agents propose. The system's owner decides capabilities and rules, and proposals drawn from documents, mails and transcripts pass a gate that is closed by default.
- A group (people and permissions, as in GitLab) is left to the central server. §11 lists what that server's schema must hold. Four points await the owner's word.
- The owner's words on runners (point at an existing GitLab runner) and OAuth are added to the central-server direction.
