# How tests are recorded and laid out, and tidy code layouts in every repository

- Date: 2026-11-30 (the owner, after test names made from task numbers)
- Belongs with: [tests that are designed](tests-designed-not-only-watched.md) and
  [how a project's repository is organised](how-a-repository-is-organised.md) (ADR-0040 item 10)

> Did you say that now tests use the task number as name? Isn't that a bit confusing?

> Does it make sense to store in the database or elsewhere bookkeeping info
> about the test (when it was created, which modules it tests, etc) just to
> avoid resorting to writting things as notes on the name of the test? This is
> not to say you should remove the names they already have, they indeed should
> be descriptive, it is to give you a direction that i think is likely more
> robust than putting the number of a sprint or the number of a task in the
> name or inside the file. Some structure for the tests other than little
> notes is likely desireable. Additionally if you go to the tests folder you
> will see dozens of tests all laid flat, even though many of them are about
> the same view or component. Do you think that layout is appropriate? Is that
> usually a good practice when dealing with tests? I am asking genuinely
> because I do not know, but my personal intuition would say that it is better
> to group into test modules per component or per element tested. No idea
> though. Probably would be ideal for you to look for good coding practices
> first so that all the repos foreman builds, including foreman itself, have
> clean, readable, tidy layouts.

## What Claude found (2026-11-30): a first look at tests, not yet at source code

**Foreman's own tests** (main at c2d2b45): 121 Python test files in one folder,
about 62,300 lines and 2,730 tests, with the helpers beside them. The largest
is `test_dashboard.py` (3,867 lines). 18 names start with `test_engine_` and 10
with `test_dashboard_`. 68 files import four or more of Foreman's packages, so
many test a behaviour that crosses packages. Some test files import others.
Six files (one of them frontend) are named after a review or a sprint (FOR-146).
53 Python files mention a task key or a sprint in their text, 257 times. The 48
frontend test files are beside the code they test.

**Practice:**
- Most of the large Python projects looked at group tests in folders by area
  (top-level folders and test files on 2026-11-30): pandas 32 and 15, Django
  216 and 1, Airflow's core unit tests 37 and 0, Celery's unit tests 12 and 3,
  PyPI's unit tests 32 and 23, Prefect 32 and 38. FastAPI is mostly flat (230
  files). The sample was chosen by hand and is not a survey.
- The convention depends on the language: Go keeps `_test.go` files beside the
  code, Maven has `src/test/java`, and Rust has a `tests/` folder for
  integration tests.
- pytest supports tests outside or inside the package, and recommends the
  `importlib` import mode for new projects. In its default mode, test files
  that are not in packages need unique names.
- *Software Engineering at Google*: a test's name says the behaviour it tests;
  test behaviours, not methods. Its test size (what a test needs in order to
  run) is separate from its scope (the code it verifies), and running a line
  is not the same as verifying it.
- coverage.py can record which lines each test ran. Test services keep each
  test's results over time, usually read from JUnit XML.

**What Foreman keeps today:** for each run, from JUnit XML, the totals and up
to 50 failed tests. No list of tests and no history for each one. A plan's
checks already link a criterion to its test.

## Claude's proposal, for the owner to decide

**Each fact about a test lives where it stays true:**

| Fact | Where it lives |
|---|---|
| What it checks, and why | the test's name and docstring |
| What it needs to run (a browser, a service, slow) | a marker in the code, so the suite runs the same without Foreman |
| Which task added, changed, moved or removed it, and when | Foreman's database, recorded at the merge and backed by git |
| Its results, time, skips and flakiness | Foreman's database, from every run's report |
| Which code it runs | measured by a coverage tool and dated with its commit; never written by hand, and never taken as proof that it verifies that code |
| Which criterion, finding or escape it answers | links in Foreman's database: from the plan, a finding or a person |

Nothing is lost for a project that stops using Foreman: the tests still say
what they check and still run. A test is identified by its path and name, so
**the layout changes before any history is kept**, and a later move is recorded
as a move.

**Layout:**
- follow the language's or framework's convention, and an existing project's
  own; never move an existing project's files unless a person asks;
- where tests have their own folder, group them by component, in the words the
  code uses, without copying its tree file by file;
- tests that cross components go under the behaviour they check, and journeys
  through the whole app have a folder of their own;
- shared helpers have one known place, and a test file never imports another;
- names say what is tested, with no task, sprint or review numbers.

**In every repository:** a project's layout is written down once, where agents
read it (its `AGENTS.md`). `foreman init` proposes one for a new project from
its language and records the one an existing project has. The planner, the
developer and the reviewer follow it, and what can be checked is checked by a
command. Source code has not been researched yet; that comes before the ADR.
