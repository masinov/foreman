"""A pass after a failure on the same commit is marked, and the unstable tests are filed (FOR-396)."""

from __future__ import annotations

from pathlib import Path

import pytest

from foreman.domain.facts import ENGINE_RAN, make_fact
from foreman.domain.findings import FINDING_SOURCES
from foreman.domain.passed_later import passed_later, passed_later_text
from foreman.mutations import MutationError, Mutations
from foreman.services.findings import read_finding
from foreman.services.task_reads import TaskReads
from resume_support import make_store_project
from test_command_step import _commit, _task
from test_sprint_instance_rows import _instance
from test_uncommitted_test_run import _run

CHECKOUT = ("tests.test_shop", "test_checkout")
SEARCH = ("tests.test_shop", "test_search")


# ── the comparison ───────────────────────────────────────────────────────


def _counts(*failed, tests=5, skipped=0, named=None) -> dict:
    listed = list(failed) if named is None else named
    return {
        "tests": tests, "passed": tests - len(failed) - skipped, "failed": len(failed), "skipped": skipped,
        "files": 1, "failed_tests": [{"suite": suite, "name": name} for suite, name in listed],
    }


def _result(exit_code=0, counts=None, *, commit="abc", command="make test", timed_out=False, **more):
    return make_fact(
        project_id="p", owner_id="t", name="tests.result", level=ENGINE_RAN, actor="_builtin:run_tests",
        subject=commit,
        value={"command": command, "exit_code": exit_code, "timed_out": timed_out, "counts": counts, **more},
    )


def _changed(value) -> list[tuple[str, str]]:
    return [(test["suite"], test["name"]) for test in value["changed_tests"]]


def test_the_tests_that_failed_then_and_passed_now_are_named() -> None:
    value = passed_later(_result(0, _counts()), [_result(1, _counts(CHECKOUT, SEARCH))])
    assert _changed(value) == [CHECKOUT, SEARCH]
    assert (value["run_number"], value["failures"][0]["ended"]) == (2, "tests_failed")
    text = passed_later_text(value)
    assert "passed on run 2" in text and "Unstable, failed then and passed now: tests.test_shop test_checkout" in text


@pytest.mark.parametrize(
    ("failure", "ended", "words"),
    [
        # A run out of time names what it had written of its report: still nothing about a test.
        ({"exit_code": None, "timed_out": True, "counts": _counts(CHECKOUT)}, "timed_out", "timed out"),
        ({"exit_code": None}, "not_run", "could not be started"),
        ({"exit_code": 127}, "not_run", "could not be started"),
        ({"exit_code": 2}, "no_test_named", "no report named a test"),
        ({"exit_code": 1, "counts": _counts()}, "no_test_named", "no report named a test"),
    ],
)
def test_what_says_nothing_about_a_test_never_names_one(failure, ended, words) -> None:
    value = passed_later(_result(0, _counts()), [_result(**failure)])
    assert ([item["ended"] for item in value["failures"]], value["changed_tests"]) == ([ended], [])
    text = passed_later_text(value)
    assert words in text and "nstable" not in text


@pytest.mark.parametrize(
    "earlier",
    [
        [],
        [_result(0, _counts())],
        [_result(1, _counts(CHECKOUT), commit="other")],
        [_result(1, _counts(CHECKOUT), command="make other")],
        [_result(1, _counts(CHECKOUT), uncommitted=True)],
    ],
)
def test_a_plain_pass_is_not_marked(earlier) -> None:
    assert passed_later(_result(0, _counts()), earlier) is None


def test_a_pass_with_uncommitted_changes_or_a_second_failure_is_not_marked() -> None:
    failed = _result(1, _counts(CHECKOUT))
    assert passed_later(_result(0, _counts(), uncommitted=True), [failed]) is None
    assert passed_later(_result(1, _counts(CHECKOUT)), [failed]) is None


@pytest.mark.parametrize(
    "now",
    [None, _counts(skipped=1), _counts(tests=4), _counts(CHECKOUT)],
    ids=["no report", "skipped now", "gone now", "still failing"],
)
def test_a_test_not_shown_to_have_passed_is_not_called_unstable(now) -> None:
    value = passed_later(_result(0, now), [_result(1, _counts(CHECKOUT))])
    assert value["changed_tests"] == [] and value["failures"][0]["not_shown"] == 1
    assert "do not show" in passed_later_text(value)


def test_each_test_is_told_by_the_last_run_it_failed_in() -> None:
    first, second = _result(1, _counts(CHECKOUT, SEARCH)), _result(1, _counts(SEARCH))
    value = passed_later(_result(0, _counts()), [first, second])
    assert {test["name"]: test["failure"] for test in value["changed_tests"]} == {
        "test_checkout": first.id, "test_search": second.id,
    }


# ── a task run by the engine ─────────────────────────────────────────────

#: Runs the n-th script of ``$STATE`` on the n-th run of the tests.
SCRIPT = """
n=$(cat {state}/n 2>/dev/null || echo 0); n=$((n+1)); echo $n > {state}/n
. {state}/run$n
"""


def _report(*failed) -> str:
    cases = "".join(
        f'<testcase classname="tests.test_shop" name="{name}">{"<failure/>" if name in failed else ""}</testcase>'
        for name in ("test_checkout", "test_search")
    )
    return (
        f"echo '<testsuite>{cases}</testsuite>' > \"$FOREMAN_TEST_REPORT_DIR/r.xml\"\nexit {1 if failed else 0}\n"
    )


class _Project:
    def __init__(self, tmp_path: Path, database: str, **settings) -> None:
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.store, self.project, self.sprint, repo = make_store_project(
            tmp_path, database,
            settings={
                "test_command": SCRIPT.format(state=self.state).strip(), "merge_approval": "auto", **settings,
            },
        )
        _commit(repo, ".gitignore", ".foreman/\n")

    def run(self, task_id: str, *scripts: str):
        """Run a task whose test step does ``scripts`` in turn; the developer commits only the first time."""

        (self.state / "n").unlink(missing_ok=True)
        for number, script in enumerate(scripts, start=1):
            (self.state / f"run{number}").write_text(script)
        task = _task(self.sprint, self.project, task_id, named_workflow="development")
        self.store.save_task(task)
        visits: list[str] = []

        def develop(tree: Path) -> None:
            if not visits:
                _commit(tree, f"{task_id}.py")
            visits.append("develop")

        self.visited = _run(self.store, self.project, task, develop=develop)
        return self.store.get_task(task.id)

    def mark(self, task):
        return self.store.facts(task.id, names=["tests.passed_later"])

    def findings(self) -> list:
        return self.store.list_findings(self.project.id)


@pytest.fixture
def shop(tmp_path: Path, database: str):
    made = _Project(tmp_path, database)
    yield made
    made.store.close()


def test_the_pass_is_marked_told_to_the_reviewer_and_the_task_goes_on(shop) -> None:
    task = shop.run("one", _report("test_checkout"), _report())

    # The pass is real: the task went on to its review and merged.
    assert (task.status, shop.visited) == ("done", ["develop", "develop", "review"]), task.blocked_reason
    [mark] = shop.mark(task)
    failed, passed = shop.store.facts(task.id, names=["tests.result"])
    assert (mark.level, mark.run_id, mark.subject) == ("engine_ran", passed.run_id, failed.subject)
    assert _changed(mark.value) == [CHECKOUT]

    evidence = str(task.completion_evidence)
    assert "passed on run 2" in evidence and "test_checkout" in evidence
    shown = TaskReads(shop.store).get_checks(task.id).facts.tests.passed_later
    assert (shown.run_number, [test.name for test in shown.changed_tests]) == (2, ["test_checkout"])

    [finding] = shop.findings()
    assert (finding.source, finding.reported_by, finding.severity) == ("engine", "foreman", "S3")
    assert finding.title == "Unstable test: tests.test_shop test_checkout"
    assert (finding.found_task_key, finding.found_commit) == (task.task_key, failed.subject.commit)
    assert task.task_key in finding.detail and failed.subject.commit in finding.detail
    assert [e.event_type for e in shop.store.list_events(run_id=passed.run_id)].count("engine.finding_reported") == 1


def test_a_second_sighting_is_added_to_the_one_finding(shop) -> None:
    shop.run("one", _report("test_checkout"), _report())
    second = shop.run("two", _report("test_checkout", "test_search"), _report())

    findings = {finding.title.split()[-1]: finding for finding in shop.findings()}
    assert set(findings) == {"test_checkout", "test_search"} and len(shop.findings()) == 2
    [sighting] = read_finding(shop.store, findings["test_checkout"])["sighting_list"]
    commit = shop.mark(second)[0].subject.commit
    assert (sighting["found_task_key"], sighting["found_commit"]) == (second.task_key, commit)
    assert second.task_key in sighting["detail"] and commit in sighting["detail"]
    assert read_finding(shop.store, findings["test_search"])["sighting_list"] == []


def test_the_same_change_of_answer_is_not_a_second_sighting(shop) -> None:
    from foreman.engine.orchestrator import ForemanOrchestrator
    from foreman.engine.unstable_tests import UnstableTests

    task = shop.run("one", _report("test_checkout"), _report())
    [mark] = shop.mark(task)
    records = ForemanOrchestrator(shop.store, roles={}, workflows={}).records
    run = shop.store.get_run(mark.run_id)
    UnstableTests(shop.store, records).report(shop.project, run, owner_id=task.id, task=task)
    [finding] = shop.findings()
    assert read_finding(shop.store, finding)["sighting_list"] == []


def test_a_command_that_could_not_start_is_said_as_that_and_files_nothing(shop) -> None:
    task = shop.run("one", "no-such-command-anywhere\n", _report())
    assert task.status == "done", task.blocked_reason
    [mark] = shop.mark(task)
    assert [item["ended"] for item in mark.value["failures"]] == ["not_run"]
    assert "could not be started" in str(task.completion_evidence) and shop.findings() == []


def test_a_timeout_is_said_as_that_and_files_nothing(tmp_path: Path, database: str) -> None:
    shop = _Project(tmp_path, database, test_timeout_seconds=3)
    try:
        late = _report("test_checkout").replace("exit 1", "sleep 60")
        task = shop.run("one", late, _report())
        assert task.status == "done", task.blocked_reason
        [mark] = shop.mark(task)
        assert [item["ended"] for item in mark.value["failures"]] == ["timed_out"]
        assert "timed out" in str(task.completion_evidence) and shop.findings() == []
    finally:
        shop.store.close()


def test_an_error_while_filing_never_stops_the_task(shop, monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(Mutations, "report_finding", broken)
    task = shop.run("one", _report("test_checkout"), _report())
    assert task.status == "done" and len(shop.mark(task)) == 1


def test_a_plain_first_pass_leaves_no_mark(shop) -> None:
    task = shop.run("one", _report())
    assert task.status == "done" and shop.mark(task) == []
    assert task.completion_evidence.tests_passed_later == ""


def test_only_the_engine_reports_as_the_engine(shop) -> None:
    assert "engine" in FINDING_SOURCES
    with pytest.raises(MutationError, match="Only the engine"):
        Mutations(shop.store, via="cli", actor="agent:developer", role="developer").report_finding(
            shop.project, title="x", severity="S3", source="engine"
        )


def test_a_sprints_check_that_passes_later_is_marked_and_files_its_tests(shop) -> None:
    """A sprint's check has no task: its finding names the commit and the check."""

    from foreman.definitions.workflows import RUN_TESTS_ROLE, WorkflowStep
    from foreman.engine.orchestrator import ForemanOrchestrator
    from foreman.engine.sprint_checks import SprintCheckRunner

    for number, script in enumerate((_report("test_search"), _report()), start=1):
        (shop.state / f"run{number}").write_text(script)
    shop.store.start_workflow_instance(_instance("sprint", shop.sprint.id, shop.project.id))
    place = shop.store.sprint_place(shop.sprint.id)
    records = ForemanOrchestrator(shop.store, roles={}, workflows={}).records
    runner = SprintCheckRunner(shop.store, records)
    step = WorkflowStep(id="check", role=RUN_TESTS_ROLE)
    ends = [runner.run(shop.project, shop.sprint, place, step) for _ in range(2)]

    assert [end.outcome for end in ends] == ["failure", "success"], ends
    [mark] = shop.store.facts(shop.sprint.id, owner_kind="sprint", names=["tests.passed_later"])
    assert _changed(mark.value) == [SEARCH]
    [finding] = shop.findings()
    assert (finding.found_task_key, finding.found_commit) == (None, ends[1].commit)
    assert "a sprint's check" in finding.detail


def test_the_reviewers_prompt_says_it(shop, monkeypatch) -> None:
    from foreman.engine.prompts import PromptBuilder

    texts: dict[str, str] = {}
    assemble = PromptBuilder.assemble

    def kept(self, *args, **kwargs):
        prompt = assemble(self, *args, **kwargs)
        role = kwargs.get("role") or next(arg for arg in args if hasattr(arg, "prompt_template"))
        texts[role.id] = prompt.text
        return prompt

    monkeypatch.setattr(PromptBuilder, "assemble", kept)
    shop.run("one", _report("test_checkout"), _report())
    assert "Unstable, failed then and passed now: tests.test_shop test_checkout" in texts["code_reviewer"]
