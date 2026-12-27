"""Filing each unstable test as a finding (ADR a-pass-after-a-failure-is-marked, ADR-0045).

A test step that passed on a commit where the same command had failed leaves
the fact ``tests.passed_later``, which names the tests that changed their
answer. Each becomes a finding the engine reports; seen again, on any task,
it is a sighting on the finding already there, by the matching every report
goes through. The same change of answer is never counted twice: the report
carries a digest of the failed result and the test, so a step run again, or
a third run that passes too, adds nothing.

Nothing here reaches the step: the pass is real and the task goes on.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping
from typing import Any

from ..domain.errors import FencedWriteError
from ..domain.facts import ENGINE_ACTOR, Fact
from ..domain.findings import cut_to_limit
from ..domain.models import Project, Run, Task
from ..domain.passed_later import PASSED_LATER, test_name
from ..history.records import RunRecords
from ..mutations import Mutations
from ..store import ForemanStore
from .finding_lines import finding_line

_LOGGER = logging.getLogger(__name__)

#: A test that cannot be relied on should be fixed, and breaks nothing by itself.
SEVERITY = "S3"


class UnstableTests:
    """Reports the tests that changed their answer on one commit."""

    def __init__(self, store: ForemanStore, records: RunRecords) -> None:
        self.store = store
        self.records = records

    def report(
        self,
        project: Project,
        run: Run,
        *,
        owner_id: str,
        owner_kind: str = "task",
        task: Task | None = None,
    ) -> None:
        """File the unstable tests the test step's ``run`` found. Never raises but for a lost lease.

        ``task`` is None for a sprint's check, which has none.
        """

        try:
            facts = self.store.facts(owner_id, owner_kind=owner_kind, run_id=run.id, names=[PASSED_LATER])
        except Exception:  # noqa: BLE001 - the pass stands whatever happens here
            _LOGGER.exception("Could not read the unstable tests of run %s", run.id)
            return
        for fact in facts:
            for test in fact.value["changed_tests"]:
                try:
                    self._report_one(project, run, task, fact, test)
                except FencedWriteError:
                    raise  # the task is another engine's now
                except Exception:  # noqa: BLE001 - one test's error never loses the others
                    _LOGGER.exception("Could not file the unstable test %s of run %s", test_name(test), run.id)

    def _report_one(self, project: Project, run: Run, task: Task | None, fact: Fact, test: Mapping[str, Any]) -> None:
        value, commit = fact.value, fact.subject.commit
        name = test_name(test)
        failure = next(item for item in value["failures"] if item["fact_id"] == test["failure"])
        where = f"task {task.task_key or task.id}" if task is not None else "a sprint's check of the default branch"
        title = f"Unstable test: {name}"
        shown = cut_to_limit("title", title) or title
        reported = Mutations(
            self.store, via="engine", actor=ENGINE_ACTOR, role=run.role_id
        ).report_finding(
            project,
            title=shown,
            # A title that was cut does not tell two tests apart; the key does (FOR-143, rule 1).
            match_text=title if shown != title else None,
            severity=SEVERITY,
            detail=cut_to_limit(
                "detail",
                f"The test {name} failed and then passed on the same commit, with no change in between. "
                f"Seen on {where}, at commit {commit}.",
            ),
            evidence=cut_to_limit(
                "evidence",
                f"On commit {commit}, run {failure['run_id']} of the test step failed "
                f"(exit {failure['exit_code']}, {failure['at']}) and its report named this test as failed; "
                f"run {run.id} passed ({fact.at}). The command: {value['command']}",
            ),
            source="engine",
            reported_by=ENGINE_ACTOR,
            found_task=task if task is not None and task.task_key else None,
            found_run_id=run.id,
            found_commit=commit,
            signal_digest=_digest(test),
            activity=lambda reported: finding_line(self.records, run, reported),
        )
        if reported.activity is not None:
            self.records.announce(reported.activity, step=run.workflow_step)


def _digest(test: Mapping[str, Any]) -> str:
    """One change of answer: the failed result (its fact, which is never reused) and the test."""

    content = json.dumps(["unstable-test", test["failure"], test["suite"], test["name"]])
    return hashlib.sha256(content.encode("utf-8", "surrogatepass")).hexdigest()


__all__ = ["UnstableTests"]
