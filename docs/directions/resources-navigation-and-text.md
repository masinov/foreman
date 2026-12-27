# Resources are compute, the left bar's logic, separation, and no explaining

- Date: owner, 2026-12-27, on the dashboard in its new look

> "While we are at it I want to note several things that don't sit right with me. First I do not really understand the resources tab inside a project. It is empty. When I was talking about resources, i was personally equating them to useable machines, gpus, cpus in clusters or any other sort of resources. I see something vague and unrelated to any project (merges? free?) It is poorly thought and executed. Second, separation of elements is still poor. Formatting of text is also poor, leaving large gaps empty in some regions. I also do not quite get the left panel's navigation. The find bar is there on top of the projects machines and the rest of the general buttons, then you can be simultaneously in a workspace tab and have a project focused down there... for what? What exactly does that mean? I do not get the logic of it all."

> "Oh and another thing: you add explanatory text to components compulsively."

**Claude, 2026-12-27.** The left bar and the Resources page were decided by
Claude as steward on 2026-12-23
([the views as one system](the-views-as-one-system.md)); the owner had not
confirmed them. What a project's Resources page shows is what steps wait for
(ADR-0051 decision 9), not machines and what they offer.

Claude's proposal, drawn and shown to the owner on 2026-12-27, approved the same
day (below):

- **The left bar shows one level at a time:** the workspace's pages, or one
  project's with the way back above them. Search is in the top bar.
- **Resources is a workspace page of compute:** this server, other machines and
  clusters, with their CPU, memory, GPUs and disk, and what runs on each. A
  project's settings say which it may use. What a step waits for is said on the
  task that waits, not on a page of its own.
- **A section begins with a tinted band across the page,** and rows have only a
  faint line. Pages use the whole width, and facts stand beside each other
  instead of far apart.
- **No sentence explains a page, a group or a field,** except where its absence
  would lead to a mistake.

The owner, 2026-12-27, on the drawings of the backlog, after asking what its
Findings and Notes tabs are:

> "Findings is okay. I agree with moving the notes section out of the backlog. Doesn't seem like it fits there."

**Claude:** Notes becomes a tab of the project's Settings; a machine's notes
stay on the machine's page; a note that waits for a decision is in Needs you.

Asked whether the drawings are the design and whether to start the layout sprint
when the present one finishes, the owner, 2026-12-27:

> "Go, buidl this."

What it led to: "The second round" in `docs/design/look/README.md` and the
amendment of 2026-12-27 in ADR-0020. It is built in three sprints: the layout,
Resources, the manager.
