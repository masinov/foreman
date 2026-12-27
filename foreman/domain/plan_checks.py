"""Whether a plan's test checks ran and passed, as the engine records and says it (ADR the-plans-checks-are-in-the-test-report).

A planner's ``test`` checks are looked up by name in the reports of the test
step's run (``engine/plan_checks.py``). What came of each is the value of the
fact ``tests.plan_checks``, about the commit tested. A check that was skipped,
failed or is absent makes the step fail. One Foreman could not match with the
reports is ``not_matched``: it is not said to have passed, it does not fail
the step, and the record says why and what a person can do.

Pure: the words here are read by the developer the step sends back to, the
reviewer, the merge and the pages.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

PLAN_CHECKS = "tests.plan_checks"

PASSED = "passed"
FAILED = "failed"
SKIPPED = "skipped"
ABSENT = "absent"
NOT_MATCHED = "not_matched"

#: The outcomes of one check that fail the test step.
NOT_PASSED = (FAILED, SKIPPED, ABSENT)

_WORDS = {
    PASSED: "passed",
    FAILED: "failed",
    SKIPPED: "skipped",
    ABSENT: "not in the test report",
    NOT_MATCHED: "could not be matched",
}


def overall(checks: Sequence[Mapping[str, Any]]) -> str:
    """``failed`` when a check did not pass, else ``not_matched`` when one could not be told, else ``passed``."""

    outcomes = {check.get("outcome") for check in checks}
    if outcomes & set(NOT_PASSED):
        return FAILED
    return NOT_MATCHED if NOT_MATCHED in outcomes else PASSED


def checks_failed(value: Any) -> bool:
    """Whether a recorded ``plan_checks`` says that a check of the plan did not pass."""

    return isinstance(value, Mapping) and value.get("outcome") == FAILED


def _with(value: Mapping[str, Any], outcomes: Sequence[str]) -> list[Mapping[str, Any]]:
    return [check for check in value.get("checks") or [] if check.get("outcome") in outcomes]


def _count(checks: Sequence[Any], of: Sequence[Any]) -> str:
    return f"{len(checks)} of the plan's {len(of)} test check{'' if len(of) == 1 else 's'}"


def check_text(check: Mapping[str, Any]) -> str:
    """One check and what happened to it: "tests/test_a.py::test_x: skipped (the reason)"."""

    detail = str(check.get("detail") or "")
    word = _WORDS.get(str(check.get("outcome")), str(check.get("outcome")))
    return f"{check.get('how')}: {word}{f' ({detail})' if detail else ''}"


def _listed(checks: Sequence[Mapping[str, Any]]) -> str:
    return "\n".join(f"- {check_text(check)}" for check in checks)


def not_passed_text(value: Mapping[str, Any]) -> str:
    """For the developer: each check that did not pass, what happened to it, and what to do. Empty when none."""

    bad = _with(value, NOT_PASSED)
    if not bad:
        return ""
    return (
        f"{_count(bad, value['checks'])} did not pass:\n{_listed(bad)}\n"
        "Each must be in the test report as passed. Change the code, or what keeps the check from "
        "running (a conftest.py, the test runner's configuration, a script that selects tests); do not "
        "edit the frozen files. If nothing on the branch can do it (the project's test command does "
        "not run the file, or the plan names a test that is not there), ask a person."
    )


def not_matched_text(value: Mapping[str, Any]) -> str:
    """The checks Foreman could not match with the reports, each with why and what a person can do."""

    unknown = _with(value, (NOT_MATCHED,))
    if not unknown:
        return ""
    return (
        f"Foreman could not tell whether {_count(unknown, value['checks'])} ran and passed:\n"
        f"{_listed(unknown)}"
    )


def evidence_text(value: Mapping[str, Any]) -> str:
    """The fact in one line, for a reviewer and the merge's evidence."""

    checks = value.get("checks") or []
    bad, unknown = _with(value, NOT_PASSED), _with(value, (NOT_MATCHED,))
    if not checks:
        return ""
    if not bad and not unknown:
        return f"The plan's test checks ({len(checks)}) are all in the test report as passed."
    said = []
    if bad:
        said.append(f"{_count(bad, checks)} did not pass: {'; '.join(map(check_text, bad))}.")
    if unknown:
        said.append(
            f"Foreman could not tell whether {_count(unknown, checks)} ran and passed: "
            f"{'; '.join(map(check_text, unknown))}. They are not shown to have passed: "
            "run each of them before approving."
        )
    return " ".join(said)


__all__ = [
    "ABSENT",
    "FAILED",
    "NOT_MATCHED",
    "NOT_PASSED",
    "PASSED",
    "PLAN_CHECKS",
    "SKIPPED",
    "check_text",
    "checks_failed",
    "evidence_text",
    "not_matched_text",
    "not_passed_text",
    "overall",
]
