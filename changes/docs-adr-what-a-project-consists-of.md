# ADR proposed: a product is capabilities and rules, its files serve them, and every task has a parent

- `docs/adr/new-what-a-project-consists-of.md` (proposed) gives the owner's model of 2026-12-02 its records: a product above the project, capabilities, rules, functions and goals, with revisions, and rename, split and merge as operations.
- Every accepted task gets a parent goal or rule. A fix gets it from the escape log, and a rule nobody wrote is proposed from the finding, with the escape's missing check as its check.
- Agents propose and the product's owner decides. Proposals drawn from documents, mails and transcripts pass a gate that is closed by default.
- File history, defects per file and what changes together are worked out from merges and findings, and are never declared.
- Its §9 lists what the central server's schema must hold. The owner's words on runners (point at an existing GitLab runner) and OAuth are added to the central-server direction.
