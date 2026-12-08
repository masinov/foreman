# A memory Foreman keeps, and loads into each step

- Date: owner, 2026-11-27; Claude's notes the same day
- Roadmap: stage 9 (`docs/ROADMAP.md`); its first step is the escape log
  (ADR-0040 item 9, sprint 70 in the timeline).

## The owner's words

After Claude found, preparing FOR-73, that Foreman's agents were given the
operator's own Claude Code memory:

> "you raise an interesting point. Persistent memory repository and memory
> loading are interesting features to add."

## What was found (2026-11-27)

Claude Code keeps a memory per person and repository
(`~/.claude/projects/<repository path>/memory/`): an index file loaded at
the start of every session, one file per fact. An agent Foreman starts in a
task worktree was given that index, because the worktree belongs to the same
repository. It is the operator's memory, written for their own sessions.
FOR-73 turns it off for agents.

## Claude's notes (2026-11-27), for the ADR of stage 9

Two kinds of memory, kept apart:
- **A person's own memory** stays theirs, and never reaches agents.
- **A memory that Foreman keeps** belongs to the project (or to the
  workspace, or a role), and Foreman loads it into the steps it is for.

What the memory Foreman keeps could be, following decisions already taken:
- **A record, like the rest of Foreman's state:** in the database, each entry
  with who wrote it, when, from which task or review, and what it rests on.
  Nothing is overwritten, so what an agent was told on a given day can be
  answered. Markdown copies, if any, are generated (ADR-0040).
- **Agents propose and people settle,** as in Assay: an entry written by an
  agent (a lesson from a send-back, a pattern seen in reviews) is a proposal
  until a person, or a project policy, accepts it. A wrong lesson in memory
  steers every later task, so this is a gate.
- **Loaded by scope, as a pointer layer** (ADR-0041 §6): workspace, project,
  role and step each get what applies to them. The index is short, and each
  entry is read when the step needs it.
- **Kept current:** an entry names the documents or code it rests on, with
  their commit (FOR-93's mechanism), and is flagged when they change. An
  entry that no longer holds is retired, not deleted.
- **Measured:** whether a lesson in memory reduces the send-backs it was
  written for (`foreman outcomes`, ADR-0034).

Where it comes from: the escape log (a fault found after review, and the check
that should have caught it); review findings that repeat; a person's
corrections at a gate; questions answered by a person (ADR-0041 §4).

Survey before the ADR (owner, 2026-11-18: integrate before building): Claude
Code's own memory and `CLAUDE.md` layering, Codex's `AGENTS.md`, Cursor's
rules and memories, Letta (MemGPT), mem0, Zep and LangMem, and Assay's model
of a statement with its source.

## 2026-12-08: what a fresh agent is told, and notes for whoever works next

**The owner's words**, in the order they were written.

With workflows above the task and tasks created by steps being designed:

> "Other things we had pending that are more important to remember now that
> we get higher level workflows and task creation: Project/system level
> memory/context. Does it make sense to start a fresh agent every time we
> need to create a task? Does it make sense to have something get a "full"
> context of what is going on, or do all agents already get a handoff so they
> get a global state? Should we implement mem0 or other systems or overkill
> for this repo?"

On Claude's answer (fresh agents stay; the full picture is the engine's
records, from which each step's context is assembled by rule and recorded; no
store of the mem0 kind; lessons as accepted records with a scope):

> "I agree with your recommendations. Unsure about the lessons though. I am
> building something i called Assay, which creates a system to manage
> documentation with clients with sourcing/who said who, levels of
> confidence, etc in order to build a reliable base for a project agents can
> use and perhaps clients can review. Because Assay will feed Foreman of
> specs and other structured info to use as context to build the projects,
> foreman is in a way adapted to receive that sort of info. I am thinking if
> lessons maybe fits here as well, and how it should be implemented for it to
> be clean."

On Claude's answer that knowledge about the product belongs to the evidence
base and Foreman only consumes and proposes statements:

> "I am not necessary against "lessons" though, they may be useful for the
> flow in order to for instance avoid stumbling twice on the same problem,
> which is likely something to happen frequently on fully fresh agentic
> flows. Say incorrect instantiation of an environment or something, idk,
> using a command that doesn't work. This is a sort of development or machine
> level knowledge that Claude Code itself stores as memories. Idk how to
> handle it on Foreman though. I do see the utility because the Claude Code
> memories are likely "lost" from subsequent runs/tasks. I want you to think
> it a bit more and ask Gemini for their opinion."

The second outside review is
`docs/proposals/2026-12-08-outside-review-of-notes-between-agents.md`. On
Claude's proposal after it (facts written by a person on a worker or a
resource, and expiring advisories):

> "I am a bit unsure still. Can you clarify the proposal? My idea was that
> the developer or reviewer could write a note that they themselves
> considered could be useful later or for other agents, not that a log of
> every failure should be passed to the agent. You seem to propose a quite
> mechanistic way of functioning and person written facts on a worker. Unsure
> about what idea of how things would work you have still. Flesh it out
> please."

And after two more rounds, on the proposal that is now decided:

> "I agree with your note's proposal."

**What was found (Claude, 2026-12-08).** The agents' memories are not lost:
the backend's own memory has been off for agents since FOR-73, so none is
written. Foreman already holds lessons written by hand in three places: lines
of the shipped developer role, a rule the engine generates when a project
names a virtual environment, and a note in the engine about one backend's
sandbox. Agents already report by their own judgement, as findings, and no
later agent is shown a finding.

**Decided (owner, 2026-12-08):** decision 7 of
`docs/adr/ADR-0053-workflows-on-record.md`. In short: knowledge is kept with the
thing it is about and lives as long as its reason; an agent may tell the
others at once, and only a person's decision makes a note stand. Against
Claude's notes of 2026-11-27 above: "agents propose and people settle" holds
for what stands, while a reported note is shown at once inside its project
unless the project says otherwise, because the owner is often away and a note
changes no gate; a note is about a project, a machine, a resource or a
backend, not a role; "rests on" for a note and measuring its effect are left
for later. The survey the direction asks for before building (owner,
2026-11-18: integrate before building) is a task of the same sprint, ahead of
the tasks that build notes.
