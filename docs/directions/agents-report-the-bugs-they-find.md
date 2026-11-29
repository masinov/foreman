# Agents report the bugs they find, and a gate turns them into tasks

- Date: 2026-11-29 (the owner, when asked to start sprint 71 with the escape log)
- Led to: [the findings ADR](../adr/ADR-0045-findings-and-the-escape-log.md)

> Another question while we are precisely at this: What if an agent detects a
> bug? Shouldn't it have some way to report it while working in order for it to
> become a new task? Should we add some bug management system inside foreman
> where all these things get reported and a gate that can also be automated
> turns them into tasks and automatically solves them or waits for human
> review?

## Claude's answer (2026-11-29), which the owner accepted ("Go.")

- Not a separate bug tracker. The backlog, the triage policy and automatic
  pickup (ADR-0021, ADR-0028) already are the second half. What is missing is
  one place that collects what is found.
- What the database showed that day: reviewers could file nothing, and 85 S3
  and S4 findings on approved reviews, over 39 tasks, had become no task by
  themselves; agents had filed 14 tasks in all, two of them fixes; nothing
  looked for duplicates (FOR-126 repeated FOR-125) or limited filings (FOR-83).
- One record, the finding. The escape log is part of it: an escape is a
  finding in work that had already merged.
- A separate agent triages, never the one that reported: it reproduces, finds
  duplicates, checks the severity, drafts the criteria. It recommends, and the
  project's policy decides. What could not be reproduced, or would change
  intended behaviour, always goes to a person.
- The order: sprint 71 builds findings with a person deciding each one, the
  escape log and FOR-83; sprint 72 the triage agent and the automatic
  policies, once there are real reports to judge them by; sprint 73 is
  ADR-0040 item 10.
