"""A pass of the tests on a commit where the same command had failed (ADR a-pass-after-a-failure-is-marked).

Nothing changed between the two runs, so the pass is real and still not a
plain pass. :func:`passed_later` compares a passing ``tests.result`` with the
earlier ones of its owner and gives the value of the fact
``tests.passed_later``, which says of each earlier run that did not pass
which of these it was:

- ``tests_failed``: its report named the tests that failed. Those the passing
  run's report shows to have passed since are the tests that changed their
  answer, and only those are called unstable;
- ``no_test_named``: it failed, and no report named a test;
- ``timed_out``, ``not_run``: it ran out of time, or could not be started or
  finished. That says nothing about a test, whatever its report holds.

A run in a tree with uncommitted changes is not a run of the commit, and is
compared with nothing, on either side (FOR-334).

Pure: the callers read the ledger.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .facts import Fact

TESTS_RESULT = "tests.result"
PASSED_LATER = "tests.passed_later"

TESTS_FAILED = "tests_failed"
NO_TEST_NAMED = "no_test_named"
TIMED_OUT = "timed_out"
NOT_RUN = "not_run"

#: What a shell exits with when it could not run the command it was given:
#: it is not executable, or it was not found.
_SHELL_COULD_NOT_RUN = frozenset({126, 127})

#: At most this many tests are named in one text; the fact names them all.
MAX_NAMED_IN_TEXT = 10
#: And at most this much of a name, which a test's parameters can make very long.
MAX_NAME_IN_TEXT = 300


def passed_later(result: Fact, earlier: Iterable[Fact]) -> dict[str, Any] | None:
    """The value of ``tests.passed_later`` for ``result``, or None when it is a plain pass (or no pass).

    ``earlier`` are the facts its owner had before it, in the ledger's order;
    only results of the same command on the same commit count.
    """

    value = _value(result)
    commit = result.subject.commit
    if result.name != TESTS_RESULT or not commit or not _passed(value) or value.get("uncommitted"):
        return None
    before = [
        fact
        for fact in earlier
        if fact.name == TESTS_RESULT
        and fact.id != result.id
        and fact.subject.commit == commit
        and _value(fact).get("command") == value.get("command")
        and not _value(fact).get("uncommitted")
    ]
    failures: list[dict[str, Any]] = []
    changed: dict[tuple[str, str], dict[str, Any]] = {}
    for fact in before:
        then = _value(fact)
        if _passed(then):
            continue
        ended = _how_it_ended(then)
        failure: dict[str, Any] = {
            "fact_id": fact.id,
            "run_id": fact.run_id,
            "at": fact.at,
            "ended": ended,
            "exit_code": then.get("exit_code"),
        }
        if ended == TESTS_FAILED:
            counts = then["counts"]
            passing = _tests_passing_since(counts, value.get("counts"))
            unnamed = max(_count(counts, "failed") - len(counts["failed_tests"]), 0)
            #: How many of its failed tests nothing shows to have passed since.
            failure["not_shown"] = len(_failed_tests(counts)) - len(passing) + unnamed
            # The last run a test failed in is the one its change of answer is told by.
            for suite, name in passing:
                changed[(suite, name)] = {"suite": suite, "name": name, "failure": fact.id}
        failures.append(failure)
    if not failures:
        return None
    return {
        "command": value.get("command"),
        "run_number": len(before) + 1,
        "failures": failures,
        "changed_tests": list(changed.values()),
    }


def _how_it_ended(value: Mapping[str, Any]) -> str:
    if value.get("timed_out"):
        return TIMED_OUT
    exit_code, counts = value.get("exit_code"), value.get("counts")
    if exit_code is None or (exit_code in _SHELL_COULD_NOT_RUN and counts is None):
        return NOT_RUN
    return TESTS_FAILED if _failed_tests(counts) else NO_TEST_NAMED


def _tests_passing_since(then: Any, now: Any) -> list[tuple[str, str]]:
    """The tests ``then`` names as failed that ``now`` shows to have passed.

    A report names only its failed tests (ADR-0035), so a test that is gone
    or skipped looks like one that passed. The counts tell: with more tests
    skipped than before, or no more passed, nothing shows that these did.
    """

    if (
        not isinstance(now, Mapping)
        or _count(now, "skipped") > _count(then, "skipped")
        or _count(now, "passed") <= _count(then, "passed")
        or _count(now, "failed") > len(now.get("failed_tests") or [])
    ):
        return []
    still = set(_failed_tests(now))
    return [test for test in _failed_tests(then) if test not in still]


def _failed_tests(counts: Any) -> list[tuple[str, str]]:
    """The failed tests a report named, each once."""

    listed = counts.get("failed_tests") if isinstance(counts, Mapping) else None
    named = (
        (str(item.get("suite") or ""), str(item.get("name") or ""))
        for item in listed or []
        if isinstance(item, Mapping)
    )
    return list(dict.fromkeys(test for test in named if any(part.strip() for part in test)))


def _count(counts: Any, name: str) -> int:
    value = counts.get(name) if isinstance(counts, Mapping) else None
    return value if isinstance(value, int) else 0


def _passed(value: Mapping[str, Any]) -> bool:
    return value.get("exit_code") == 0 and not value.get("timed_out")


def _value(fact: Fact) -> Mapping[str, Any]:
    return fact.value if isinstance(fact.value, Mapping) else {}


def test_name(test: Mapping[str, Any]) -> str:
    """A test as a text names it: its suite and its name."""

    return " ".join(part for part in (str(test.get("suite") or "").strip(), str(test.get("name") or "").strip()) if part)


test_name.__test__ = False  # type: ignore[attr-defined]  # not a test, whatever pytest thinks of the name


def passed_later_text(value: Mapping[str, Any]) -> str:
    """The fact in plain words, for a reviewer: that it passed on a later run, and what the earlier ones were."""

    failures: Sequence[Mapping[str, Any]] = value.get("failures") or []
    changed: Sequence[Mapping[str, Any]] = value.get("changed_tests") or []
    said = [
        f"The tests passed on run {value.get('run_number')} of the same command on this commit; "
        f"{'an earlier run' if len(failures) == 1 else f'{len(failures)} earlier runs'} did not pass, "
        "and no commit was made in between."
    ]
    if changed:
        names = ", ".join(test_name(test)[:MAX_NAME_IN_TEXT] for test in changed[:MAX_NAMED_IN_TEXT])
        more = len(changed) - MAX_NAMED_IN_TEXT
        said.append(
            f"Unstable, failed then and passed now: {names}{f', and {more} more' if more > 0 else ''}."
        )
    for failure in failures:
        ended, exit_code = failure.get("ended"), failure.get("exit_code")
        if ended == TIMED_OUT:
            said.append("An earlier run timed out, which says nothing about a test.")
        elif ended == NOT_RUN:
            said.append("An earlier run could not be started or finished, which says nothing about a test.")
        elif ended == NO_TEST_NAMED:
            said.append(f"An earlier run failed (exit {exit_code}) and no report named a test.")
        elif failure.get("not_shown"):
            said.append(
                f"An earlier run failed (exit {exit_code}); the reports do not show that "
                f"{failure['not_shown']} of the tests that failed in it ran and passed now."
            )
    return " ".join(dict.fromkeys(said))


__all__ = [
    "NOT_RUN",
    "NO_TEST_NAMED",
    "PASSED_LATER",
    "TESTS_FAILED",
    "TESTS_RESULT",
    "TIMED_OUT",
    "passed_later",
    "passed_later_text",
    "test_name",
]
