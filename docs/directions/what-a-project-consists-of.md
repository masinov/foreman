# What a project consists of: capabilities, rules, elements, functions and goals

- Date: the owner, 2026-12-02; Claude's survey and model the same day.
- Survey: [`docs/proposals/2026-12-02-what-a-project-consists-of-survey.md`](../proposals/2026-12-02-what-a-project-consists-of-survey.md).
  Parts of it are superseded by the model below. Areas are dropped, and its
  capability is narrowed.
- Leads to: an ADR on the model and its data, before the central server's schema
  (`docs/adr/ADR-0046-what-a-project-consists-of.md`, FOR-165); then a design pass
  for its pages (FOR-166).

## The owner's words

It began with marking a backlog task done, after two tasks finished outside
Foreman had to be cancelled (FOR-156, FOR-161):

> "Should we allow tasks from the backlog to be marked as done?"

> "I think perhaps we need some other higher structure? The reason i believe i
> initially set the rule for tasks in the backlog to first belong to a sprint to
> be completed is that, first, i did not want agents inside foremant to do them
> without being in a sprint (which we wont allow anyway) and second because i
> wanted them to be somewhat classified under a group that maybe explained the
> feature or whatever that they belong to, the group of changes they belong to. A
> task does not necessarily have to belong to a feature, it may be somewhat
> miscellaneous maintenance work, refactoring, something changed here and there
> that may be hard to classify, but i think that perhaps it would be nice to be
> able to classify them so that it is easier to search for them and projects dont
> become a just a flat list of 1000 sprints with 10000 tasks. Do you understand?
> Jira has epics, but perhaps this is not the correct abstraction here either.
> What do you think?"

> "Can we decompose what a project consists of? I think we are getting onto
> something deeper and very relevant, perhaps even tangential to Assay. A project
> has an ontology, correct? Elements, and a history of each element. Features
> that may encompass various elements (or be holistic)... Can you research this
> first? It may even be very useful to be able to somehow display this so
> projects can be navigated based on the pieces that form it, their history and
> how they relate to each other and which functions they fulfill."

On the word for what a project does:

> "Figure Client A or Client B, which we already evaluated. What name is more
> suitable that fits them and the rest of projects we work on?"

On Claude's first answers. The word was chosen to avoid clashes, and a task was said to need no goal:

> "I am not really following you. First you choose "capability" just because
> you don't want the name to clash with ML features or other things that you
> found in the projects. I thought the discusion was not about which word to use,
> but about which word implies, with their subtle differences as apparent
> synonyms, but it is clear that you interpreted the difference as purely
> superfluous. Second, you say contradictory things: not every task must have a
> goal, while at the same time saying "the sprint is doing the part of a goal",
> being that most tasks are in sprints. Why wouldn't the goal be, perhaps, a more
> concrete form of the sprint title in those cases? And why do you claim that
> "fixes to goals" are not... goals on themselves? "Fix this defect" seems like a
> goal: The goal of the task is to fix the defect found by the previous task, or
> whatever. I do think there is an overlap with the name of the task, because the
> name of the task usually IS the goal of the task, perhaps summarized. Again give
> it a deep thought because these frictions don't make much sense. You can
> research further, search online if you need."

> "I always have issues with these ontologies because they are, frequently,
> diffuse. For instance: Is a button being clickable a feature? A capability? Is
> it being able to solve top sheets problems a capability? And then is it being
> able to respect X and Y constraint also a capability, or a feature? Think the
> ontology through carefully."

On the model below:

> "Good. I like that much better."

On who decides, and on depth:

> "3 agreed. They are product decisions. I'd add another source however for the
> "software factory" aspect: They may also be drawn autonomously from project
> sources: documentation, mails, transcripts, etc. That is another gate, although
> it will generally be closed and a human will be in charge of those decisions:
> the "owner" of the project. 6 - File level is fine for now. We can add more
> granularity later if we need it, which I doubt we will. Ellaborate on 4. Do you
> mean file paths or paths to find elements in say a web?"

> "Go with your choice for 4. It is settled. Proceed."

## The model (Claude, 2026-12-02; accepted by the owner)

Ontologies go diffuse for three reasons:
- "Feature" is defined to cover everything. FODA's definition is "a user-visible aspect, quality, or characteristic".
- Kinds are told apart by size, and size is continuous.
- What the system does is mixed with the conditions it must meet.

Here, each kind is told apart by the kind of statement, with one test each, and never by size.

### What the product is

| Kind | What it is | Test |
|---|---|---|
| **Element** | A part of the implementation | You can point to it: for now, a file |
| **Capability** | A request an actor can make of the system, and the result it gets back | The actor gets something it values on its own and could stop there (Cockburn's user-goal level). Its identity is actor + kind of request + kind of result. A parameter does not make a new capability |
| **Rule** | A must or never about a capability (which requests it accepts, which conditions its results meet, how fast or reliably), or about elements (such as backend layering) | It can be checked against one result or against the code. Breaking it makes a result wrong, not missing |
| **Function** | Not a thing: the link from an element to what it serves | "This element exists so that…", naming a capability or a rule |

**A feature is not a kind. It is the name of a change:** a goal that adds a capability, adds or changes rules, or adds a way to reach a capability. Once the change lands, the rules it touched keep its name in their history.

For any statement, ask in order:
1. Can you point to it? It is an element.
2. Does it say must, never, at most or within? It is a rule.
3. Can an actor ask for it and walk away with a result? It is a capability.
4. Does it say what a part is for? It is a function.
5. Does it describe something added or changed? It is a feature, which means a goal.

Worked examples:
- **"The button is clickable"** is an element and its state. Its function is to let the designer start a solve, which serves a capability. "No solve starts without a drawing" is a rule on that capability's requests.
- **"It can solve top-sheet problems"** is a capability: the designer asks with a top-sheet problem and gets a sheet layout back. It is separate from beam-and-block layout because the result is a different kind of thing.
- **"It respects constraints X and Y"** is two rules of that capability.
- **Client A's load zones** is a feature, meaning a change. It widened which drawings the layout capability accepts and added spacing rules per zone. It is not a new capability.
- **Client B's capabilities:**
  - fineness at a given time: the nowcast and the 15/30/45-minute forecasts are one capability, with the horizon as a parameter;
  - setpoint prescription;
  - stop risk.

  Mill-state reconstruction and data ingestion are elements whose function serves those capabilities. No actor asks for them.
- **Qualities** are rules that span capabilities, such as "every claim traces to a source" or "bad input returns an error code".

### What we intend: goals

*Corrected on 2026-12-03 (the decisions below): a rule is not a goal, a defect does not write a rule, and a task's parent, when it has one, is a goal.*

- **Goals form one tree, of any depth.** There are no fixed levels such as epic or story (KAOS refinement).
- **A task is a leaf goal.** Its title is the statement, its acceptance criteria the done condition, and its role the agent.
- **A sprint carries a goal; it is not one.** When a sprint has a theme, its title becomes a goal with a done condition. A mixed sprint lists the goals it advances.
- **An achieve goal changes the product and closes when met.** When it changes what an actor gets, its name is the feature. When it changes only elements, it is a refactor.
- **A rule is a standing goal.** It never closes.
- **A defect is a result that breaks a rule,** often a rule nobody wrote. A fix is a leaf goal that restores the rule. If the rule was never written, the fix writes it, which is the escape log's missing check (ADR-0045).
- **Every task has a parent:** a goal it advances, or a rule it restores. The parent is rarely typed by hand:
  - a fix gets it from the escape log: the open goal of the task that introduced the defect, otherwise the rule it broke;
  - a task filed under a goal inherits it;
  - for anything else, the manager proposes a parent and a person accepts or changes it.

## The decisions (owner, 2026-12-02)

1. **The words:** capability, rule, element, function, and feature as the name of a change. These are the meanings above.
2. **Every task has a parent** goal or rule. A task is itself a goal, and the sprint carries a goal. *(Revised 2026-12-03, below: a task's parent, when it has one, is a goal.)*
3. **Capabilities and rules are product decisions,** taken by the project's owner, or by its manager under the owner's policy. Agents propose. A rename, split or merge is a recorded operation. They may also be drawn autonomously from the project's sources (documentation, mails, transcripts). That is a gate, closed by default, and the project's owner decides. For a project with an Assay base, such proposals come from Assay's commitments.
4. **No separate areas.** Path groups stay as they are: named sets of file patterns, used for routing (`changed:<group>`). Navigation uses the directory tree and the path groups a project names. A function links any set of files (a file, a directory or a path group) to a capability or a rule. Entry points (pages, API endpoints, CLI and CAD commands) are the next granularity if one is ever needed, ahead of functions or classes.
5. **Qualities are rules,** not capabilities.
6. **Elements are files for now.** Finer granularity only if a need appears.

The earlier question, whether a backlog task can be marked done, is superseded. A task is classified by its parent goal or rule, not by its sprint.

## On the ADR's draft (owner, 2026-12-03)

The draft named the level above the repository "product":

> "Instead of product, perhaps we can call it group, like github and gitlab do?
> Just a thought. Mostly because I am not sure if everything that will be
> developed with foreman will be products, which somewhat implies selling it."

Claude proposed "system" (the repositories an actor's requests cross; a
capability is already "a request an actor can make of the system"), and
"group" for people and permissions on the central server:

> "Good, system is okay. About goal closing: I am okay by it being closed by a
> decision, but i disagree about that decision being taken always by a person.
> If that is the case every task will essentially require human interaction,
> since basically all tasks are goals."

- **The level above the repository is a system.** (Claude also proposed
  "group" for people and permissions; the owner had meant grouping, linking
  things together, which is settled below as one system using another.)
- **A goal closes by a decision, and policy says who takes it.** A task closes
  as today, by its review and merge. A goal above tasks closes under the
  policy `goal_closing` (the manager by default, or automatic, or a person).

On a task's parent, after Claude explained it as "a goal or a rule":

> "Not following much. Why are you mixing goals and rules and (did we agree on
> features?) as if they were equivalent objects or sources of category?"

On "a fix always says which rule it restores":

> ""A fix always says which rule it restores". Unsure about what you mean by
> this. Why should a fix be tied to a rule? We discussed that for instance the
> optimization model's constraints were rules. But a dropdown may not work or a
> backend endpoint may have a bug in how it traverses a set of indexes in a
> list. Does that fix a rule?"

> "Can you think carefully? I we have been going back and forth with it a few
> turns and you keep leaping into things you shouldnt. I think you are mostly
> there, but because you tend to leap to a conclusion too fast i want you to
> actually sit carefully and think whether you have everything tied."

**Claude's correction** (the ADR follows it):
1. Decision 2 becomes: a task is a goal; its parent, when it has one, is a
   goal; a sprint carries goals; every task is placed in the system by the
   files it changes, through their functions.
2. The model drops "a rule is a standing goal" and "a defect is a result that
   breaks a rule". A defect is the system not doing what it should: most break
   a capability (no result, or a wrong one), some break a rule. A defect does
   not write a rule.
3. A repository that two systems use is a system of its own.
4. A goal stays within one system.

On points 3 and 4:

> "I don't quite get how you propose to manage this. I am not opposed in
> principle, in fact I can see applications for it, for instance we spoke (not
> going to implement it, but we talked about it) about a common login system
> for all the internal projects. Would make sense that it could be included as
> part of other complex systems so that it could be developed in parallel to
> other components maybe to ensure compatibility. That is an application I
> see. But how would the grouping work?"

Claude: the grouping is a link, not a container. The common login is a system
of its own, with its own owner. A record of Client A rests on a record of the
login system (the rule "every layout request comes from a signed-in designer"
rests on the capability "verify an identity"), so a change to the login
system's record tells every system resting on it ("the basis changed"). A goal
belongs to one system, and its tasks may be in projects of the systems it uses;
each decision stays with the owner of what it changes.

> "Good. I agree with you. Just to clarify when i mentioned groups i meant the
> act of grouping or linking things together, not groups of people or anything
> of the sort. But yes, agreed."

**Decided (owner, 2026-12-03), revising decision 2 and the model above:**
1. A task is a goal. Its parent, when it has one, is a goal. A sprint carries
   goals. Every task is placed in the system by the files it changes, through
   their functions.
2. A rule is not a goal, and a defect does not write a rule. A defect is the
   system not doing what it should: most break a capability (no result, or a
   wrong one), some break a rule.
3. A repository that several systems use is a system of its own. One system
   uses another by resting its capabilities and rules on the other's.
4. A goal belongs to one system. Its tasks may be in its own system's projects
   and in projects of the systems it uses.

## Claude's notes for the ADR (2026-12-02)

- **A capability spans repositories.** Client A's load zones touch the DesktopApp plugin, the API and the optimizer. Client B's prescription touches the backend and the frontend. Each repository is a Foreman project today, so this needs a level above the repository, which the central server needs too. That is why the ADR comes before the central server's schema.
- **Assay meets this model at one seam:**
  - rules and capabilities rest on commitments;
  - elements at a merge commit are artifacts;
  - a task's "Rests on" entry is a binding without a role or a stable target id;
  - the "document changed" notice is a role-blind propagation finding.

  Assay is not bent to Foreman (`assay-and-foreman.md`).
- **Copy three of Assay's ideas:**
  - nothing is overwritten (capabilities and rules are revisioned);
  - renames and splits are operations;
  - a generated summary is never a basis.
- **First slice, cheapest first:**
  - file history from the merges Foreman records (`task_merges` and the merge payload's file list);
  - defects per file;
  - what changes together, with generated files and very large merges left out;
  - then the capability and rule tables, and a task's parent.

  Pages come only after a design pass (`docs/directions/the-views-as-one-system.md`).
- **Two words collide with Assay:** "finding" and "rests on". The ADR should choose Foreman's names deliberately.

## The words on the screens (owner, 2026-12-03)

Asked whether Foreman's project should be shown as "repository" and the
system as "project":

> "I'd go with project so it can be clearly distinguished from the
> github/gitlab repository."

Foreman's project stays "project" (one repository and its work); the level
above is "system".

## Changes nobody declared (owner, 2026-12-03)

Claude proposed that a task's reviewer send back a task that changes what an
actor gets (the system's user, not an agent) without declaring it:

> "Okay, but maybe a different role is appropriate for this? One that maybe
> triggers once per sprint instead of on every task? In a normal business i
> think that the product manager or product owner or something like that that
> ensures the product stays within a certain standard? Unsure. We could add it
> to the reviewer role if you consider that's better."

Claude agreed: once per sprint, in the review of the whole sprint planned for
the sprint workflows (phase 3). It reads the sprint's merges against the
system's capabilities and rules. A wanted change becomes a proposed revision
for the owner; an unwanted one becomes a finding.
