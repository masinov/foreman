# ADR accepted: a system is capabilities and rules that its files serve, and the work is a tree of goals

- `docs/adr/ADR-0046-what-a-project-consists-of.md` gives the owner's model its records. A system sits above the project. Capabilities, rules and functions form one side, goals and tasks the other, with revisions, and rename, split, merge and retire as operations. Foreman's project keeps its name.
- The two sides meet in two ways. A goal or task can declare a change to a capability or rule, which is decided before the work starts. All other work is placed by the files a merge or a finding touches, through their functions. Changes nobody declared are found by the sprint's review.
- A task's parent, when it has one, is a goal. A fix goes under the goal of the task that let the defect in, while that goal is open. A defect does not write a rule.
- A repository that several systems use is a system of its own. One system uses another by resting its capabilities and rules on the other's. A goal may have tasks in the systems it uses.
- Goals close under a policy, `goal_closing`, which defaults to the manager. Agents propose. The system's owner decides capabilities and rules. Proposals drawn from documents, mails and transcripts pass a gate that is closed by default. §11 lists what the central server's schema must hold.
- The owner's words on runners and OAuth are added to the central-server direction: Foreman points at an existing GitLab runner, and sign-in uses OAuth.
