"""The result CI gave a commit of a project's default branch (ADR ci-on-the-default-branch).

Foreman's merges rest on its own test step, so CI can fail on the default
branch and nobody is told. Foreman therefore reads what CI said of each commit
it sees the remote's default branch at, and keeps it: this module has the
record, and the rules that say what the forge's answer comes to and how often
to ask. Nothing here asks (``foreman.forge``) or stores (``store/ci.py``).

A result is only ever as good as what was read: a run that was cancelled, one
that did not start and a word this module does not know are never a pass.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

#: The trigger of ``engine.attention_needed`` for a failed run, and for a forge
#: that could not be read for :data:`TELL_UNREAD_AFTER`.
CI_FAILED = "ci_failed"
CI_UNREAD = "ci_unread"

#: The project's events: a commit CI failed on, the pass that ended it, and a
#: person who put it aside.
CI_FAILED_EVENT = "ci.failed"
CI_PASSED_EVENT = "ci.passed_again"
CI_ASIDE_EVENT = "ci.put_aside"
CI_EVENTS: tuple[str, ...] = (CI_FAILED_EVENT, CI_PASSED_EVENT, CI_ASIDE_EVENT)

#: What is known of a commit. ``none`` is final as well: CI did not run for it,
#: was cancelled or never ended, and that is neither a pass nor a failure.
WAITING = "waiting"
PASSED = "passed"
FAILED = "failed"
NO_RESULT = "none"

#: The forge's words for how a run or a job ended, that mean it failed.
FAILING_WORDS = frozenset({"failure", "timed_out", "startup_failure"})
#: Those that say nothing against a pass, when another run of the commit did pass.
IDLE_WORDS = frozenset({"skipped", "neutral"})
PASSING_WORD = "success"

#: The longest name of a job that is kept, and how many jobs of one commit are.
NAME_LIMIT = 120
JOBS_KEPT = 20

#: After this long without a run the commit has none: a forge makes them within seconds.
NO_RUN_AFTER = timedelta(minutes=30)
#: A failure is told once every run of the commit ended, and after this long at the latest.
FAILED_AT_THE_LATEST = timedelta(hours=1)
#: A commit whose runs never end is not asked about for longer than this.
GIVE_UP_AFTER = timedelta(hours=24)
#: A person is told, once, of a forge that could not be read for this long.
TELL_UNREAD_AFTER = timedelta(hours=1)

#: How long after a push it is first asked: no CI ends sooner.
FIRST_LOOK_AFTER = timedelta(minutes=1)
#: After a request that failed: doubled each time, up to the longest.
RETRY_FIRST = timedelta(minutes=1)
RETRY_LONGEST = timedelta(minutes=15)
#: A repository the forge says is not there (a private one, without a token) is asked about again after this.
RETRY_NOT_THERE = timedelta(hours=12)


@dataclass(frozen=True, slots=True)
class CiJob:
    """A job that failed: its name, which is text from outside, and its address, which Foreman built."""

    name: str
    url: str

    def as_dict(self) -> dict[str, str]:
        return {"name": self.name, "url": self.url}


@dataclass(frozen=True, slots=True)
class CiRun:
    """One run of CI for a commit, as the forge told it."""

    id: int
    commit: str
    #: What tells the runs of one workflow from another's: the last one of each counts.
    workflow: str
    name: str
    url: str
    ended: bool
    #: How it ended, in the forge's own word; empty while it runs.
    word: str
    created_at: datetime

    @property
    def failed(self) -> bool:
        return self.ended and self.word in FAILING_WORDS


@dataclass(frozen=True, slots=True)
class Verdict:
    """What the runs of one commit come to: a final state, and the runs that failed."""

    state: str
    #: Why there is no result, for ``none``.
    detail: str = ""
    failed: tuple[CiRun, ...] = ()


@dataclass(slots=True)
class CiCommit:
    """A commit the remote's default branch was seen at, and what CI said of it."""

    project_id: str
    commit: str
    branch: str
    #: The repository at the forge: ``github.com/<owner>/<name>``.
    source: str
    seen_at: str
    state: str = WAITING
    detail: str = ""
    jobs: tuple[CiJob, ...] = ()
    #: The tasks merged since the commit seen before it, the latest merge first.
    task_ids: tuple[str, ...] = ()
    #: The commit seen before it.
    previous: str | None = None
    settled_at: str | None = None
    #: When CI passed again after it failed here, and on which commit.
    green_at: str | None = None
    green_commit: str | None = None
    aside_at: str | None = None
    aside_by: str | None = None
    aside_reason: str | None = None
    told_at: str | None = None
    #: The order the commits were seen in.
    seq: int = 0

    @property
    def waits(self) -> bool:
        """Whether its failure waits for a person: not ended by a pass, and not put aside."""

        return self.state == FAILED and self.green_at is None and self.aside_at is None


@dataclass(slots=True)
class CiReading:
    """How reading a project's CI goes: when it last worked, and since when it does not."""

    project_id: str
    #: What was read, and with which token's name: another is another reading.
    source: str
    token_env: str = ""
    read_at: str | None = None
    next_at: str | None = None
    failing_since: str | None = None
    failures: int = 0
    #: Why it could not be read, in a sentence of Foreman's own.
    problem: str = ""
    told_at: str | None = None


def moment(text: str) -> datetime:
    """A stored time as a moment in UTC."""

    at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def outside_text(value: object, *, limit: int = NAME_LIMIT) -> str:
    """Text from outside on one line: no control or direction characters, and no longer than ``limit``.

    It is shown and never followed: no address in it is opened or made a link.
    """

    shown = "".join(
        " " if unicodedata.category(char) in ("Cc", "Zl", "Zp") else char
        for char in str(value if value is not None else "")
        if unicodedata.category(char) not in ("Cf", "Cs", "Co", "Cn")
    )
    text = " ".join(shown.split())
    return text if len(text) <= limit else f"{text[: limit - 1].rstrip()}…"


def judge(runs: Iterable[CiRun], *, age: timedelta, all_listed: bool) -> Verdict | None:
    """What the runs of one commit come to, or None while there is more to wait for.

    ``age`` is how long ago Foreman saw the commit, and ``all_listed`` is False
    when the forge's list may have been too short to hold its runs.
    """

    last: dict[str, CiRun] = {}
    for run in sorted(runs, key=lambda run: run.id):
        last[run.workflow] = run
    latest = tuple(last.values())
    if not latest:
        if age >= GIVE_UP_AFTER or (all_listed and age >= NO_RUN_AFTER):
            return Verdict(NO_RESULT, "CI did not run for it.")
        return None
    failed = tuple(run for run in latest if run.failed)
    if not all(run.ended for run in latest):
        if failed and age >= FAILED_AT_THE_LATEST:
            return Verdict(FAILED, failed=failed)
        return Verdict(NO_RESULT, "CI had not ended a day later.") if age >= GIVE_UP_AFTER else None
    if failed:
        return Verdict(FAILED, failed=failed)
    words = {run.word for run in latest}
    if PASSING_WORD in words and words <= IDLE_WORDS | {PASSING_WORD}:
        return Verdict(PASSED)
    said = ", ".join(sorted(outside_text(word.replace("_", " "), limit=40) for word in words - {PASSING_WORD}))
    return Verdict(NO_RESULT, f"CI ended without a result: {said}.")


def look_again_after(age: timedelta, *, with_token: bool) -> timedelta:
    """How long to wait before asking again about a commit seen ``age`` ago.

    Without a token the whole server has 60 requests an hour, so it asks less
    often than with one, and less often the longer a run takes.
    """

    if age < timedelta(minutes=30):
        return timedelta(seconds=30) if with_token else timedelta(minutes=2)
    if age < timedelta(hours=3):
        return timedelta(minutes=2) if with_token else timedelta(minutes=5)
    return timedelta(minutes=15)


def retry_after(failures: int) -> timedelta:
    """How long to wait after the ``failures``-th request in a row that failed."""

    return min(RETRY_FIRST * 2 ** min(max(failures, 1) - 1, 10), RETRY_LONGEST)


def names_of(jobs: Sequence[CiJob], *, shown: int = 3) -> str:
    """The failed jobs as a sentence lists them, each in quotes: they are not Foreman's words."""

    names = [f'"{job.name}"' for job in jobs[:shown]]
    if len(jobs) > len(names):
        names.append(f"{len(jobs) - len(names)} more")
    return " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else "".join(names)


def red_since(commits: Iterable[CiCommit], failure: CiCommit) -> CiCommit | None:
    """The commit CI has failed since, without a pass between it and ``failure``; None when that is the first.

    ``commits`` are the last one seen first.
    """

    first: CiCommit | None = None
    for commit in commits:
        if commit.seq >= failure.seq:
            continue
        if commit.state == PASSED:
            break
        if commit.state == FAILED:
            first = commit
    return first
