# A test result is established once, by the engine

- Date: owner, 2026-12-09
- Led to: `docs/adr/ADR-0054-a-test-result-is-established-once.md`
- Earlier, on the same subject: [Tests that are designed, not only watched](tests-designed-not-only-watched.md)
  (the owner said on 2026-12-09 that the tiers in it were "not really my idea").

## What the owner saw and said (2026-12-09)

On one task of another project, whose tests drive a real application on the
owner's own computer, the developer ran the whole suite before handing over
(15 minutes), the test step ran it again (16 minutes), and the reviewer ran it a
third time, all on the same commit, while the owner sat at that computer.

> That's crazy dude. The amount of time wasted on useless tests is unreal

> I do not understand what is the purpose of the workflow model if the tests
> get run by the developer, in the test step and then by the reviewer again.

> Should the full test suite of a project run every time we change something?
> Imagine we were developing the Linux kernel and I rename a variable. Should i
> run the millions of tests just because of that or is it enough that the
> dependent files that may use that variable have the name updated?

> Research good practices on testing because it seems like you have an inbuilt
> tendency to over test. You as Claude, and maybe most agents, because all I
> used end up doing on their own more or less the same thing: Build
> repositories of thousands of tests and run them all every time they change
> something. This was a nice addition in the beginning since it made
> development much more stable, but clearly the developers of these LLMs have
> not taken the issue one step further into something a bit more structured and
> quickly explodes out of control. I am sure somebody else has found this issue
> with agents as well, which you will likely find if you search online. So do
> that, deep research on how tests should actually be run and how our workflow
> should work for it to be robust but agile and not absurdly wasteful in time
> and tokens for no extra gain in precision.

## What was looked at (Claude, 2026-12-09)

- **Why three runs.** Three rules each asked for one and none knew of the
  others: the developer's prompt ("run the test suite yourself"), the
  workflow's test step, and the reviewer's prompt with the rule that an
  approval lists a test run (ADR-0052).
- **Foreman's record, 4 to 9 December, 172 tasks of two projects.** Of 122
  reviews, one sent work back, for a logic error found by reading. The test
  step failed 17 times in 145 after a developer's hand-over, although
  developers were told to run the whole suite first. Of the other project's
  eight failures, about six were not caused by the change (the desk, and
  timing-sensitive tests).
- **Research** (`docs/proposals/2026-12-09-testing-practice-for-coding-agents.md`).
  No large project runs every test on every change. Coding agents add test
  code at about twice the human ratio, and the one study that varied how many
  tests a model writes found no significant change in the tasks solved. A run
  by the harness is the check with measured value. No source measures a
  developer, a gate and a reviewer running one suite on one commit.
- **An outside review** (Gemini 4 Neon,
  `docs/proposals/2026-12-09-outside-review-of-how-tests-run.md`) agreed on the
  engine's run as the one that counts, argued against a new "check" concept
  beside the command step, path groups and the merge's requirements, and found
  that the reviewer's run was enforced by the engine and not only asked.
- **What an earlier arrangement showed.** Until 2026-12-07 the reviewer was
  told not to run the suite again and to run only what it doubted. Its reviews
  took 7 to 27 seconds and built nothing (ADR-0052). So the reviewer keeps
  having to run something of its own.

## The design settled with the owner (2026-12-09)

One rule: **a test result is a fact about one commit, established once by the
engine, and every step that needs it reads that fact.**

- The developer runs the tests its change touches while it works. It is not
  asked for the whole suite as proof.
- The engine's test step is the one run that counts.
- The reviewer does not run the project's whole test command again when the
  engine's result for the commit is on record. It still runs something of its
  own to approve: the tests the change adds or changes, and what the engine has
  not run.
- A project's test command writes its report, so the record has which tests
  ran.
- A command is not run twice on one commit: the command step reuses a recorded
  pass and never a failure. (Withdrawn the same day: see "Changed the same
  day" below.)
- A slow suite is a step of a workflow: the fast commands at the task, the
  slow ones once on the integrated branch at the level of a sprint. Nothing new
  is added beside the command step, the path groups, a step's needs and the
  merge's requirements.
- For the other project the owner's computer is the scarce thing: at the task,
  the unit tests and the screen tests the task changed; the whole screen suite
  once at the sprint's end.

The owner's decision:

> Good. With all our back and forths we have settled a solid design. Apply it
> with the interpretation you have made. Actually develop it yourself by hand,
> including the colliding tasks in foreman that collide with it marking them
> done when you finish them.

## Changed the same day: a step that is entered runs (2026-12-09)

The reuse of a recorded pass was built with the command step and merged.
The owner then asked what it was for:

> Code comes back a second time to the test step, but in the same commit it
> was before. In that case, it does not run the tests again? Why would the
> code come back exactly as it was when it was sent back though?

The record answered: in five days it had never happened after a pass (13 of
144 test runs were on a commit already run on, each after a failure). On the
step's switch for it:

> Do you think "once_per_commit" is the right abstraction? Be honest with
> yourself.

> Personally I think that if you are going to add that sort of flow control
> you should simply put "limit_per_commit" or "max_times_per_commit" or
> something like that, right? More abstract, more general, gives room for
> different kinds of flow at the exact same cost. My opinion.

> Do whatever you consider is best. Your choice, not mine. If you are
> absolutely, positively sure that is the best design, then do so. If you
> don't, then find the better design.

What was chosen (Claude): neither the switch nor a count on the step. A step
that is entered runs; which steps a task enters is the workflow's routes'
to say (ADR-0041), where a count already exists (`visits:<step>>=<n>`). Of
the eight runs this project repeated on unchanged code, seven passed the
second time, so a limit for a commit would have stopped tasks that only
needed the retry. The reuse and its switch were removed; ADR-0054 decision 5
has the reasons.

## Left open

- Skipping the tests for a change to documents only. It needs the merge's
  declared requirements (FOR-284).
- Whether a branch brought up to date with `main` is reviewed again or only
  tested again.
- A test failure the change did not cause still counts against the developer's
  step (ADR-0041's ladder).
