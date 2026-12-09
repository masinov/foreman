# A task's whole test command runs once: the engine's result is read, not produced again

- The developer is asked to run the tests its change touches while it works, no longer the whole test command before it hands over. The test step runs the whole command once on the commit, and that result is the one the review and the merge read.
- The code reviewer does not run the project's whole test command again when the completion evidence says the tests passed at the branch head. It still has to run something of its own to approve: the tests the change adds or changes, a test it doubts, a fix's new test against the code without the fix. With no result on record for the branch head it runs the tests as before.
- The rule that an approval lists a test run that passed is unchanged (ADR-0052 decisions 2 to 4).
- Decided with the owner on 2026-12-09: `docs/directions/tests-established-once-by-the-engine.md` and its ADR. The research and the outside review behind it are in `docs/proposals/`.
- Give a project's `test_command` its report (`--junitxml="$FOREMAN_TEST_REPORT_DIR/pytest.xml"` for pytest) so the record has the counts and the tests that failed.
