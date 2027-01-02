# ADRs

Architectural Decision Records for Foreman belong in this directory.

Create an ADR only when a decision becomes an active implementation constraint.
Do not create speculative ADRs before code depends on them.

## How to add a decision

1. Write it as `docs/adr/new-<slug>.md`, with the title line
   `# ADR-XXXX: <Title>` and a `- Status:` line (`accepted`, `proposed`,
   `superseded by ADR-NNNN`; a parenthesis after the word is a note and stays
   out of the index). Refer to it by that path in documents (`.md`,
   `.markdown`, `.rst`, `.adoc`), and in any other file (code, tests,
   configuration) as `ADR <slug>`, which stays true when it is numbered. Do not
   pick a number.
2. When the task merges, Foreman gives the file the next free number: it is
   renamed to `ADR-NNNN-<slug>.md`, its title line gets the number, references
   to the `new-<slug>.md` path in documents are rewritten, and the index below is
   regenerated. All of it is in the merge commit; the branch is not changed.
   Code is never rewritten there: code that names the `new-<slug>.md` file is
   sent back to the developer before the tests run, with what to write instead.
3. Foreman refuses a merge that would leave two ADRs with the same number, and
   names the files.
4. Never edit the index below by hand. It is generated from each ADR's title and
   status; what stands above the marker line is kept. The folder is the project
   setting `adr_dir` (`docs/adr` by default).

Numbered files are `ADR-0001-short-title.md`.

<!-- foreman:adr-index - generated from each ADR's title and status; edit the ADRs, not this list -->

## Index

| ADR | Title | Status |
|---|---|---|
| ADR-0001 | Runner Session And Backend Contract | accepted |
| ADR-0002 | Dashboard Data-Access Boundary | accepted |
| ADR-0003 | Web UI And API Boundary | accepted |
| ADR-0004 | Dashboard Backend Framework | accepted |
| ADR-0005 | Schema Migration Strategy | accepted |
| ADR-0006 | Sprint Autonomy Levels And Agent Decision Gates | accepted |
| ADR-0007 | Sprint Planner Chat Session | superseded by ADR-0022 |
| ADR-0008 | Completion Truth Contract | accepted |
| ADR-0009 | Multi-Model Endpoints Via Role Environment | accepted |
| ADR-0010 | Tiered Review, LLM-Judged Evidence, and the Escalation Ladder | accepted |
| ADR-0011 | The Resident Engine And The Project Engine Lock | accepted |
| ADR-0012 | One git worktree per task, and the operator's checkout is off limits | accepted |
| ADR-0013 | Intake Endpoint And API Tokens | accepted |
| ADR-0014 | Autonomy As Policy | accepted |
| ADR-0015 | Durable Notification Delivery | accepted |
| ADR-0016 | Dashboard Browser-Origin Defence | accepted |
| ADR-0017 | Host-Level Settings Are Operator-Only | accepted |
| ADR-0018 | Completion Evidence Is Facts, Not A Score | accepted |
| ADR-0019 | The Dashboard API Is Versioned And Has One Error Shape | accepted |
| ADR-0020 | Dashboard Design v7 Is The UI Reference, And How The Frontend Is Built | accepted |
| ADR-0021 | The Backlog Is A Place, Not A Sprint | accepted |
| ADR-0022 | The Manager Proposes, A Person Confirms | accepted |
| ADR-0023 | Agent sandbox, first cut | accepted |
| ADR-0024 | A project's own roles and workflows live in the database | accepted |
| ADR-0025 | The engine finishes a sprint only in an autonomous project | accepted |
| ADR-0026 | A Branch Is Current Before It Is Merged | accepted |
| ADR-0027 | A workflow is sound before it is saved | accepted |
| ADR-0028 | Foreman starts backlog work, and acceptance is its permission | accepted |
| ADR-0029 | On a task page the side bar is the conversation with the task's agents | accepted |
| ADR-0030 | A task's answers are in plain sight, and More holds what is rare | accepted |
| ADR-0031 | A checkout on the default branch follows the merge | accepted |
| ADR-0032 | The backend is built in layers, and a test holds them | accepted |
| ADR-0033 | A note is for the developer | accepted |
| ADR-0034 | Outcome numbers | accepted |
| ADR-0035 | Tests Are Counted From JUnit Reports | accepted |
| ADR-0036 | A Finished Sprint Is Tagged | accepted |
| ADR-0037 | A Record Belongs To A Run, A Sprint Or The Project | accepted |
| ADR-0038 | A Step's Repository Facts Are Recorded When It Ends | accepted |
| ADR-0039 | The Engine Runs One Task at a Time | accepted |
| ADR-0040 | A Method For The Agents, And A Repository Without Shared Logs | accepted |
| ADR-0041 | Workflows Route On Facts, And Roles Declare What They Touch | accepted |
| ADR-0042 | A Role Returns Its Record In A Fenced Block | accepted |
| ADR-0043 | The Work Is Paused, Not The Engine | accepted |
| ADR-0044 | The Reviewer Runs In The Backend's Sandbox, In Its Own Clone | accepted |
| ADR-0045 | What Is Found Is A Finding, And An Escape Is One Kind | accepted |
| ADR-0046 | A System Is Capabilities And Rules That Its Files Serve, And The Work Is A Tree Of Goals | accepted |
| ADR-0047 | One Foreman Server Per Company, Postgres, Its Own Sign-In, And Workers That Connect Out | accepted |
| ADR-0048 | Foreman Supports Python 3.12 Only | accepted |
| ADR-0049 | A Merge A Person Made By Hand Is Recorded As The Task's Merge | proposed |
| ADR-0050 | People: Administrators, Owners And Members, And Who Is Responsible For A Task | accepted |
| ADR-0051 | Several Tasks At Once In One Project | Accepted |
| ADR-0052 | The code reviewer runs the change's tests, on the project's model, and a refused review is done again once | accepted |
| ADR-0053 | Workflows On Record | Accepted |
| ADR-0054 | A test result is established once, by the engine, and the steps after it read it | accepted |
| ADR-0055 | agy, The Antigravity CLI, As A Third Backend | accepted |
| ADR-0056 | People may sign in over plain http at addresses the operator names | accepted |
| ADR-0057 | How a step with no task is queued, leased and held for a worker | accepted |
| ADR-0058 | An Engine Runs One Version, And Restarts Itself Onto The Next | accepted |
| ADR-0059 | A Definition That Cannot Be Used Holds The Project, Not The Engine Or Its Tasks | accepted |
| ADR-0060 | A Task's Merge Record Is Corrected By Its Own Act, And The Earlier One Is Kept | proposed |
| ADR-0061 | An Agent Reports What It Made Outside The Repository, And An Owner Confirms It | accepted |
| ADR-0062 | A Pass After A Failure On The Same Commit Is Marked | accepted |
| ADR-0063 | An Approval Holds Only For The Acceptance Criteria It Judged | accepted |
| ADR-0064 | The Plan's Checks Are In The Test Report As Passed | accepted |
| ADR-0065 | The Plan's Checks Fail Before The Work Starts | accepted |
| ADR-0066 | What Is Done On A Copy Of The Database Stays In The Copy | accepted |
| ADR-0067 | A person puts the manager in charge, and Foreman holds it to what they allowed | accepted |
| ADR-0068 | Foreman reads what CI said of the default branch, beside the engine, and tells a person when it failed | accepted |
