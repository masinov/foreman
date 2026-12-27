# Checks that fail before the work (`chosen_tests_command`)

For a project whose tasks a planner plans. Decided in
`docs/adr/ADR-0065-the-plans-checks-fail-before-the-work.md` (FOR-399).

A planner writes checks before the developer starts. One that passes already
proves nothing. With the setting `chosen_tests_command`, Foreman runs the plan's
`test` checks on the planner's commit and sends the plan back when one does not
fail. Without it nothing is run, and the task's page and the reviewer say "not
shown to fail before the work started".

## Setting it

On the project's settings page, **Tests**, **Command for chosen tests**, or:

```bash
foreman config <project> --set 'chosen_tests_command=./venv/bin/python -m pytest --continue-on-collection-errors --junitxml="$FOREMAN_TEST_REPORT_DIR/checks.xml" {tests}'
```

`{tests}` becomes the test files the plan's checks are in, as paths from the
repository's root, separated by spaces. The command runs in the root of the
task's working copy. It must write JUnit XML reports to
`$FOREMAN_TEST_REPORT_DIR`: Foreman reads there how each check ended, not from
the exit status.

| Tool | Command |
|---|---|
| pytest | `./venv/bin/python -m pytest --continue-on-collection-errors --junitxml="$FOREMAN_TEST_REPORT_DIR/checks.xml" {tests}` |
| unittest, with unittest-xml-reporting | `./venv/bin/python -m xmlrunner -o "$FOREMAN_TEST_REPORT_DIR" {tests}` |
| vitest in the root | `npx vitest run --reporter=default --reporter=junit --outputFile.junit="$FOREMAN_TEST_REPORT_DIR/checks.xml" {tests}` |
| vitest in `frontend/` | `npx --prefix frontend vitest run --root frontend --reporter=default --reporter=junit --outputFile.junit="$FOREMAN_TEST_REPORT_DIR/checks.xml" {tests}` |

- pytest needs `--continue-on-collection-errors`. A check often imports what does
  not exist yet, and without the option pytest stops there and runs no other.
- Do not `cd frontend` first: the paths are from the repository's root.
- unittest takes a file only when its folders can be imported (`tests/__init__.py`).

**A project with more than one tool** names a script that sorts the files:

```bash
#!/usr/bin/env bash
# scripts/chosen_tests.sh: runs the test files it is given.
python=() script=()
for file in "$@"; do
  case "$file" in *.py) python+=("$file") ;; *) script+=("$file") ;; esac
done
status=0
if [ ${#python[@]} -gt 0 ]; then
  ./venv/bin/python -m pytest --continue-on-collection-errors \
    --junitxml="$FOREMAN_TEST_REPORT_DIR/python.xml" "${python[@]}" || status=$?
fi
if [ ${#script[@]} -gt 0 ]; then
  npx --prefix frontend vitest run --root frontend --reporter=default --reporter=junit \
    --outputFile.junit="$FOREMAN_TEST_REPORT_DIR/vitest.xml" "${script[@]}" || status=$?
fi
exit $status
```

with `bash scripts/chosen_tests.sh {tests}` as the setting. Keep the quotes in
`"$@"` and `"${python[@]}"`.

**What is refused when you save it:** a command without `{tests}`; `{tests}`
inside quotes or backticks, or joined to another word (`--only={tests}`), for
Foreman quotes each name itself; more than one line; a quote left open.

## What a file may be called

A file's name comes from an agent, and it goes into a command. Foreman puts one
there only when it is made of letters, digits and `. _ - / @ + = , : % [ ]`,
and it is quoted. Any other name is not run, and the plan goes back so that the
planner names the file otherwise. The name of a test is never in the command.

## What happens

| A check | Then |
|---|---|
| failed, its file could not be loaded included | The plan is applied. The failure's text is kept and the reviewer reads it. |
| passed, was skipped (`xfail` and `todo` too), or did not run, also because the time limit ended it | The plan is not applied. The planner's step runs again and is told which, within its `max_visits`; then the task blocks and says why. |
| Foreman could not tell (no report, one it cannot trace, a worker that did not answer) | The task goes on. It is said that the check was not shown to fail, and why. |

The run is made as the test step's is: on the server or a worker
(`tests_run_on`), within `test_timeout_seconds`, holding the resources the
test step needs, and marked as an agent's step, so its code cannot use a
person's sign-in.

**It applies only before the work.** Once a developer's step has run, or
somebody else committed to the branch, a plan made again is applied without a
run: its checks may pass by then, as they should. A check shown to fail earlier
keeps that while its file is the same.

**A criterion the code already meets** cannot have a test that fails. The planner
gives it `command` or `judgement`. To pass a plan yourself, move the task on:
`foreman task move <task> --to develop --reason ...`.

## Where to read it

- The task's **Checks** tab, "Plan's checks before the work", with how each failed.
- Beside the merge's decision, when they were not shown to fail.
- The **Timeline** and `foreman task timeline <task>`: the fact
  `tests.plan_checks_before` (`docs/guide/the-ledger-of-facts.md`).
- The reviewer's completion evidence.
