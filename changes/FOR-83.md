# A cap on what one task's agents file by signal, and no repeated filings

- New project setting `max_filings_per_task` (default 10; 0 to 1000): the most findings and tasks one task's agents may file by `signal.finding` and `signal.task_created` together, over all its runs, so a retry, an Unblock, a loop or a worker restart gets no fresh allowance. Past it the filing is refused with a `signal.rejected` event (shown in the Activity) and the step carries on.
- A `task_created` whose title repeats a filed, open, planned, in progress, blocked or declined task of the project is refused, naming that task; one that repeats a done or cancelled task is filed.
- Sightings, refused filings, findings collected from reviews, and what a person or the intake API files do not count. The count is kept by the filing task's key (new table `agent_task_filings`, migration 44, and the findings' own events), so pruning events or deleting a filed task does not lower it.
- A `task_created` signal sent again files nothing new, and a refused signal sent again is recorded once.
- MANUAL: "What agents may file".
