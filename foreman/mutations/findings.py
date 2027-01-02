"""Findings (ADR-0045): reporting one, and a person's decisions on it.

Reporting is open to agents, reviews and people; an exact repeat is a
sighting on the finding already there (section 4). Every other change is a
decision, and only a person may take one (section 6): an agent, the engine,
the manager (a session's command) and another system are refused here,
whatever surface they came through. Accepting and declining may also be
proposed by the manager and confirmed by a person (ADR-0022): the decision is
then that person's. The other decisions have no proposal.

Each operation is one transaction: accepting several findings into a new
task makes the task and every decision, or nothing. Accepting always makes a
new task: findings are never attached to a task somebody else wrote
(ADR-0045 section 3, rule 1).
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from uuid import uuid4

from ..domain.escapes import (
    CHECK_PERSON,
    CHECK_VERIFIED,
    MISSED_BY,
    EscapeFacts,
    EscapeStatus,
    escape_criterion,
    escape_status,
    task_roles,
)
from ..domain.findings import (
    BEING_FIXED,
    CLOSED_BY_HAND,
    DECLINED,
    FINDING_SOURCES,
    FIXED,
    OPEN,
    OPEN_AGAIN,
    SEVERITIES,
    STATE_WORDS,
    UNDECIDED_STATES,
    INSIDE,
    NO_PATH,
    OUTSIDE,
    OWN_FOLDER,
    OWN_FOLDER_KEY,
    Finding,
    ReviewCollection,
    collectable_verdicts,
    classify_path,
    criteria_for,
    cut_to_limit,
    description_for,
    has_visible,
    key_number,
    match_key,
    normalize_title,
    one_line,
    outside_path_key,
    parse_time,
    review_items,
    review_match_text,
    review_title,
    too_long,
)
from ..domain.models import Event, Project, Task
from .backlog import FiledTask
from ..repo.escape_checks import clean_check_path, verify_check
from ..repo.worktrees import DEFAULT_WORKTREE_ROOT, CheckoutFolders, WorktreeError, checkout_folders, is_project_checkout
from .base import THE_FILER, FilingRefused, MutationBase, MutationError

#: States a repeat is a sighting on whenever a match is in one (rule 4).
_STANDING_STATES: frozenset[str] = frozenset({OPEN, OPEN_AGAIN, BEING_FIXED})

#: Makes the Activity line of a collecting, from its row and what it made;
#: None for no line.
CollectionActivity = Callable[[ReviewCollection, "CollectedFindings"], Event | None]

#: The role review findings are reported under, by the engine or a person's retry.
_COLLECTOR_ROLE = "_builtin:merge"

#: Surfaces that are never a person, whatever role they carry.
_NOT_A_PERSON_VIA: frozenset[str] = frozenset({"engine", "policy"})


#: The statuses of a task that a `task_created` signal with the same title repeats.
_REPEATABLE_STATUSES: tuple[str, ...] = (
    "triage",
    "todo",
    "in_progress",
    "blocked",
    "declined",
)
_STATUS_WORDS = {
    "triage": "filed, waiting for a person",
    "todo": "open or planned",
    "in_progress": "in progress",
    "blocked": "blocked",
    "declined": "declined",
}


@dataclass(frozen=True)
class ReportedFinding:
    """Where a report landed: a new finding, or a sighting on one already there.

    ``sighting`` is True for an exact repeat recorded on ``finding``.
    ``came_back`` is the fixed (or closed by hand) finding a new one repeats.
    """

    finding: Finding
    sighting: bool = False
    came_back: Finding | None = None
    #: The same agent signal was recorded before (``signal_digest``): nothing new was written.
    already_seen: bool = False
    #: The Activity line written with it, in its transaction (``activity``), if any.
    activity: Event | None = None


@dataclass(frozen=True)
class CollectedFindings:
    """A task's review findings, collected at its merge: what each became."""

    task_key: str
    results: tuple[ReportedFinding, ...]
    #: The Activity line written with it, in its transaction, if any.
    activity: Event | None = None
    #: The person who retried it; None when the engine collected it at the merge.
    retried_by: str | None = None
    #: True when the task was deleted: its reviews went with it, and nothing was collected.
    task_deleted: bool = False

    @property
    def reported(self) -> int:
        return sum(1 for result in self.results if not result.sighting)

    @property
    def sighted(self) -> int:
        return sum(1 for result in self.results if result.sighting)


@dataclass(frozen=True)
class AcceptedFindings:
    """Findings accepted into the one new task made for them.

    ``notes`` say, for each finding that names an introducing task, whether
    its missing check became a criterion, and why not when it did not.
    """

    task: Task
    findings: tuple[Finding, ...]
    notes: tuple[str, ...] = ()


class _Unset:
    """The default of an escape field a change leaves alone (``None`` or empty clears it)."""

    def __repr__(self) -> str:  # pragma: no cover - debugging only
        return "UNSET"


UNSET: object = _Unset()


@dataclass(frozen=True)
class EscapeSet:
    """A finding after its escape fields were set: whether it is an escape, and what to know."""

    finding: Finding
    status: EscapeStatus
    notes: tuple[str, ...] = ()


class FindingMutations(MutationBase):
    """Reporting findings, and a person's decisions on them."""

    # ── who may ──────────────────────────────────────────────────────────

    def acting_as_person(self) -> bool:
        """True when this change is a person's own, not an agent's, the engine's or the manager's."""

        return self._as_a_person() and self.proposal_id is None

    def _as_a_person(self) -> bool:
        """True when a person makes this change: by hand, or by confirming the proposal that holds it."""

        return (
            self.role == "human"
            and self.via not in _NOT_A_PERSON_VIA
            and not (self.actor or "").startswith("agent:")
        )

    def _require_person(self, verb: str, *, may_be_proposed: bool = False) -> None:
        """Refuse a decision that is not a person's.

        ``may_be_proposed`` is for the decisions the manager may propose: a
        person who confirms one decides it (ADR-0045 section 6), and the
        manager itself while a person has put it in charge (ADR manager-in-charge).
        """

        if self.proposal_id is not None and not may_be_proposed:
            raise MutationError(
                f"A manager's proposal cannot {verb} a finding: a person decides findings "
                "(ADR-0045 section 6)."
            )
        if may_be_proposed and self.mandate is not None:
            return
        if not self._as_a_person():
            who = self.actor or self.role
            raise MutationError(
                f"Only a person may {verb} a finding (ADR-0045 section 6); {who} "
                f"({self.role}, via {self.via}) may not."
            )

    # ── reporting ────────────────────────────────────────────────────────

    def report_finding(
        self,
        project: Project,
        *,
        title: str,
        severity: str,
        detail: str | None = None,
        evidence: str | None = None,
        path: str | None = None,
        source: str | None = None,
        reported_by: str | None = None,
        found_task: Task | None = None,
        found_run_id: str | None = None,
        found_commit: str | None = None,
        signal_digest: str | None = None,
        filing_limit: int | None = None,
        match_text: str | None = None,
        activity: Callable[[ReportedFinding], Event | None] | None = None,
        introduced_by: object = UNSET,
        missed_by: object = UNSET,
        missing_check: object = UNSET,
    ) -> ReportedFinding:
        """Record a finding, or a sighting of one already there (ADR-0045 section 4).

        Every text field has a limit (``FIELD_LIMITS``); a longer one is
        refused, naming the field and the limit. A path is stored relative to
        the repository, whichever checkout it was written from (the project's
        folder, the task's worktree, the review sandbox; ``_where``); a path
        outside the repository, or the repository's own folder, is not stored
        as one: it is kept in the detail, with a note that counts towards the
        detail's limit, and in the match key, evened out as paths are, the
        folder's with a key no file has (FOR-143, rules 1 and 3; FOR-155).

        ``match_text`` is the whole text the title was made from, when the
        title is shorter (a review finding's): the match key holds it as a
        digest, so what tells two reports apart is all compared even where
        less is stored (FOR-143, rule 1).

        ``signal_digest`` names an agent's signal (its task, step and
        content): a signal recorded before lands on nothing new, so a resumed
        stream or a retried step that sends it again is one finding.

        ``filing_limit`` is ``max_filings_per_task`` for an agent's signal: a
        report that would make a new finding for a task whose agents have
        filed that many is refused (``FilingRefused``), after the replay and
        repeat checks, so a replay or a sighting never counts or is refused,
        in the transaction that would write the finding, so two reports at
        once cannot both take the last place.

        A title is one line: line breaks and other control characters become
        single spaces, and a title left empty is refused (rule 6), so a
        finding's text never adds a criterion to the task it is accepted
        into. An exact repeat (same project, path without its line, title
        evened out) is a sighting or a finding that came back, as
        ``_repeated`` decides (rule 4). A sighting never changes a decision.

        ``found_task`` is the task it was found at, recorded by its key; a
        run given with it must be one of that task's.

        ``activity`` makes the line a task's Activity shows for it (an agent's
        report or sighting, ADR-0045 section 2, rule 4): it is saved in the
        same transaction, so a kill cannot keep the finding without its line,
        and a signal sent again after one finds both. It is not called for a
        signal already recorded.

        ``introduced_by``, ``missed_by`` and ``missing_check`` (the escape
        log, section 5) are a person's: they are set on the new finding, and
        refused for anyone else. A report that is only a repeat of a finding
        already there is refused when it carries them, since it would
        change nothing: set them on that finding.
        """

        escape_given = any(value is not UNSET for value in (introduced_by, missed_by, missing_check))
        if escape_given:
            self._require_person("set what let a defect through on")
        for name, value in (("title", title), ("path", path), ("detail", detail), ("evidence", evidence)):
            reason = too_long(name, value)
            if reason:
                raise MutationError(f"Refused: {reason}.")
        clean_title = one_line(title)
        if not has_visible(clean_title):
            raise MutationError("A finding needs a title with something visible in it.")
        clean_severity = _severity(severity)
        person = self.acting_as_person()
        source = source or ("person" if person else "agent")
        if source not in FINDING_SOURCES:
            raise MutationError(
                f"Unknown source {source!r}; expected one of: {', '.join(FINDING_SOURCES)}."
            )
        if (source == "person") != person:
            raise MutationError(
                "A finding's source is `person` exactly when a person reports it."
            )
        if source == "engine" and self.via != "engine":
            raise MutationError("Only the engine reports a finding whose source is `engine`.")
        clean_path, path_note, own_folder = self._where(project, path)
        detail = (detail or "").strip() or None
        key_path = clean_path
        if path_note is not None:
            # Not stored as the path, but kept in the detail and in the key:
            # two different outside paths are two findings (FOR-143, rule 1).
            key_path = OWN_FOLDER_KEY if own_folder else outside_path_key(path)
            detail = f"{detail}\n\n{path_note}" if detail else path_note
            reason = too_long("detail", detail)
            if reason:
                raise MutationError(
                    f"Refused: {reason}, with the note about its path ({len(path_note)} "
                    "characters) that counts towards it."
                )
        key = match_key(key_path, clean_title, text=match_text)
        reporter = (reported_by or self.actor or self.role or "").strip() or "unknown"
        found_at = {
            "source": source,
            "reported_by": reporter,
            "severity": clean_severity,
            "found_run_id": found_run_id,
            "found_commit": found_commit,
            "signal": signal_digest,
        }

        with self._one_transaction():
            if found_task is not None:
                # A finding an engine files from a step is a write about that
                # task: refused once the engine's lease on it has gone.
                self.store.assert_task_fence(found_task.id)
            if signal_digest:
                seen = self.store.finding_of_signal(project.id, signal_digest)
                if seen is not None:
                    return ReportedFinding(finding=seen, sighting=True, already_seen=True)
            found_task_key = self._check_found_at(project, found_task, found_run_id)
            found_at["found_task_key"] = found_task_key
            repeated, standing = self._repeated(project.id, key)
            came_back: Finding | None = None
            if repeated is not None:
                if standing and escape_given:
                    raise MutationError(
                        f"This repeats {repeated.finding_key}, which is already recorded; "
                        f"set what let it through on {repeated.finding_key} instead."
                    )
                if standing:
                    self._finding_event(
                        repeated,
                        "finding.sighted",
                        title=clean_title,
                        path=clean_path,
                        detail=detail,
                        evidence=(evidence or "").strip() or None,
                        **found_at,
                    )
                    return self._with_activity(
                        ReportedFinding(finding=repeated, sighting=True), activity
                    )
                came_back = repeated
            if filing_limit is not None and signal_digest and found_task_key:
                self._check_filing_limit(project, found_task_key, filing_limit, "finding")
            now = self._now().isoformat()
            finding = self.store.save_finding(
                Finding(
                    id=f"finding-{uuid4().hex[:12]}",
                    project_id=project.id,
                    finding_key="",
                    title=clean_title,
                    detail=detail,
                    severity=clean_severity,
                    evidence=(evidence or "").strip() or None,
                    path=clean_path,
                    match_key=key,
                    source=source,
                    reported_by=reporter,
                    found_task_key=found_task_key,
                    found_run_id=found_run_id,
                    found_commit=(found_commit or "").strip() or None,
                    recurrence_of=came_back.id if came_back is not None else None,
                    created_at=now,
                )
            )
            self._finding_event(
                finding,
                "finding.reported",
                title=finding.title,
                path=finding.path,
                came_back=(
                    {"id": came_back.id, "key": came_back.finding_key}
                    if came_back is not None
                    else None
                ),
                **found_at,
            )
            if escape_given:
                self._set_escape(
                    project,
                    finding,
                    introduced_by=introduced_by,
                    missed_by=missed_by,
                    missing_check=missing_check,
                )
            return self._with_activity(
                ReportedFinding(finding=finding, came_back=came_back), activity
            )

    def _responsible_for_fix(self, project: Project, findings: Sequence[Finding]) -> object:
        """Who a fix task is the responsibility of (ADR-0050 section 3).

        The responsible person of the tasks its findings were found in, when
        they name one person between them. Findings found in tasks of several
        people, or of nobody, leave it to the owners; findings found in no
        task (reported by hand) are the work of whoever accepts them.
        """

        sources = []
        for key in dict.fromkeys(f.found_task_key for f in findings if f.found_task_key):
            source = self.store.task_by_key(project.id, key)
            if source is not None:
                sources.append(source)
        if not sources:
            return THE_FILER
        named = {self._inherited_responsible(source) for source in sources}
        return named.pop() if len(named) == 1 else None

    def file_task_by_signal(
        self,
        project: Project,
        task: Task,
        *,
        signal_digest: str,
        limit: int,
        title: str,
        **file_args: object,
    ) -> tuple[FiledTask | None, str | None]:
        """File a task an agent's ``task_created`` signal asked for (ADR-0045 section 4).

        ``task`` is the task whose step sent it. Returns ``(filed, None)``, or
        ``(None, key)`` for a signal recorded before: it filed ``key``, and
        this one files nothing new (a resumed stream, a retried step).

        Refused with ``FilingRefused``, in the transaction that would write
        the task, after the replay check:

        - a title that repeats, evened out as a finding's is, a task of the
          project that is open, planned (``todo``), blocked, filed or
          declined; the message names it. A done or cancelled task is not
          repeated: that work is over, and the title is free.
        - a task whose agents have filed ``limit`` findings and tasks by
          signal. A refused filing is never counted.

        The filing is recorded by the filing task's key (``agent_task_filings``),
        in the same transaction as the task, so the count never depends on
        events, which retention prunes, or on the filed task, which can be
        deleted. A task with no key (none is made without one) is not limited.
        """

        clean = (title or "").strip()
        with self._one_transaction():
            self.store.assert_task_fence(task.id)
            earlier = self.store.agent_task_filing(project.id, signal_digest)
            if earlier is not None:
                return None, earlier
            filer = task.task_key
            if filer:
                fresh = self.store.task_by_key(project.id, filer)
                if fresh is None or fresh.id != task.id:
                    raise MutationError(f"Unknown task: {filer}")
            wanted = normalize_title(clean)
            if has_visible(wanted):
                for key, status, existing in self.store.task_titles_with_status(
                    project.id, _REPEATABLE_STATUSES
                ):
                    if normalize_title(existing) == wanted:
                        raise FilingRefused(
                            f"Refused: this repeats task {key} ({_STATUS_WORDS[status]}): "
                            f"{one_line(existing)!r}. It was not filed."
                        )
            if filer:
                self._check_filing_limit(project, filer, limit, "task")
            # Derived work is its source task's person's (ADR-0050 section 3).
            file_args.setdefault("responsible", self._inherited_responsible(task))
            filed = self.file_task(project, title=clean, **file_args)  # type: ignore[arg-type]
            if filer:
                self.store.save_agent_task_filing(
                    project.id,
                    digest=signal_digest,
                    task_key=filer,
                    filed_task_key=filed.task.task_key,
                    created_at=self._now().isoformat(),
                )
            return filed, None

    def _check_filing_limit(
        self, project: Project, task_key: str, limit: int, what: str
    ) -> None:
        """Refuse a filing when the task's agents have filed ``limit`` already. Inside the transaction."""

        filed = self.store.agent_filings_count(project.id, task_key)
        if filed >= limit:
            raise FilingRefused(
                f"Refused: task {task_key} has filed {filed} findings, tasks and notes by signal, "
                f"which is its limit (max_filings_per_task = {limit}); this {what} was not "
                "filed. Say it in your report, or leave it for a person."
            )

    def _where(self, project: Project, path: str | None) -> tuple[str | None, str | None, bool]:
        """A reported path as stored, the note the detail keeps when it is not stored, and whether it is the repository's own folder.

        ``(path, None, False)`` for a path inside the repository, relative to
        it; ``(None, None, False)`` for no path (a line number alone is none).
        A report with no path reads no settings. A path is checked against the
        project's folder and worktree root, as configured and as resolved;
        under a root another project may share, only this project's own task
        worktrees and sandboxes are the repository (``is_project_checkout``),
        decided by name where the folder is gone. When the project's settings
        do not validate, an absolute path is not checked: it is kept in the
        detail, which says why (FOR-143, rule 3).
        """

        written = one_line(path)
        if not written:
            return None, None, False
        relative_text = written.replace("\\", "/")
        if not (relative_text.startswith(("/", "~")) or re.match(r"^[A-Za-z]:/", relative_text)):
            return self._where_relative(project, path)
        try:
            folders = checkout_folders(project)
        except WorktreeError as exc:
            return None, (
                "Reported path, not checked because the project's settings do not "
                f"validate ({one_line(str(exc))[:300]}): {written}"
            ), False
        checkout = self._checkout_test(project, folders)

        clean, kind = classify_path(
            path, repo=folders.repo, worktree_root=folders.roots, checkout=checkout
        )
        if kind == OUTSIDE and written.startswith("/"):
            # Written through a symlink the configured folders do not name
            # (a root configured as its real path, written through a link):
            # the path as resolved, as far as it still exists.
            try:
                resolved = os.path.realpath(re.sub(r"/{2,}", "/", written))
            except (OSError, ValueError):
                resolved = written
            if resolved != written:
                clean, kind = classify_path(
                    resolved, repo=folders.repo, worktree_root=folders.roots, checkout=checkout
                )
        return self._stored(clean, kind, written)

    @staticmethod
    def _stored(clean: str | None, kind: str, written: str) -> tuple[str | None, str | None, bool]:
        if kind == INSIDE:
            return clean, None, False
        if kind == NO_PATH:
            return None, None, False
        if kind == OWN_FOLDER:
            return None, f"Reported path, the repository's own folder: {written}", True
        return None, f"Reported path, outside the repository: {written}", False

    def _where_relative(self, project: Project, path: str | None) -> tuple[str | None, str | None, bool]:
        """A relative path as stored: it reads no settings to be kept.

        It is relative to the checkout it was written in, so it is stored as
        written, normalised. One that goes through the project's worktree
        root (``.foreman/worktrees/<key>/``) is stored relative to that
        worktree, and a worktree's folder itself is the repository's own
        folder. When the settings do not validate the root is taken to be the
        default one. One that climbs out of its folder is outside the
        repository.
        """

        written = one_line(path)
        clean, kind = classify_path(path, repo=())
        if kind != INSIDE:
            return self._stored(clean, kind, written)
        try:
            folders = checkout_folders(project)
            repos, roots = folders.repo, folders.roots
            checkout = self._checkout_test(project, folders)
        except (WorktreeError, OSError, ValueError):
            # Not checked against this project's worktrees: the default root,
            # and any folder under it.
            repos, roots, checkout = ("/repo",), (f"/repo/{DEFAULT_WORKTREE_ROOT}",), None
        try:
            through, through_kind = classify_path(
                f"{repos[0]}/{clean}", repo=repos, worktree_root=roots, checkout=checkout
            )
        except (OSError, ValueError):
            return clean, None, False
        if through_kind == INSIDE:
            return through, None, False
        if through_kind == OWN_FOLDER:
            return self._stored(None, OWN_FOLDER, written)
        return clean, None, False

    def _checkout_test(self, project: Project, folders: CheckoutFolders) -> Callable[[str], bool] | None:
        """Whether a folder under a shared worktree root is the project's: an error says it is not."""

        if not folders.shared:
            return None

        def checkout(name: str) -> bool:
            try:
                return is_project_checkout(
                    project, name, is_task_slug=lambda slug: self._is_task_slug(project, slug)
                )
            except Exception:  # noqa: BLE001 - a path that cannot be checked is outside
                return False

        return checkout

    def _is_task_slug(self, project: Project, slug: str) -> bool:
        """True when ``slug`` is the key of one of the project's tasks, or a key in its merges.

        A task deleted since is still known by its merge (``task_merges``).
        Another project that derives the same key prefix is not matched by
        the prefix: only a key this project has.
        """

        return (
            self.store.task_by_key(project.id, slug) is not None
            or bool(self.store.task_merges(project.id, slug))
        )

    def _with_activity(
        self,
        reported: ReportedFinding,
        activity: Callable[[ReportedFinding], Event | None] | None,
    ) -> ReportedFinding:
        """Save the Activity line of a report, inside the report's transaction."""

        if activity is None:
            return reported
        event = activity(reported)
        if event is None:
            return reported
        self.store.save_event(event)
        return replace(reported, activity=event)

    def _repeated(self, project_id: str, key: str) -> tuple[Finding | None, bool]:
        """The finding an exact repeat lands on, and whether it is a sighting (rule 4).

        Each match is resolved to the finding it repeats (a duplicate to its
        original). A finding is as recent as the newest match that resolves
        to it, by when that match was made: its key's order, never a
        sighting or a decision, and never by the key of an original that does
        not itself match.

        - If any is open, open again or being fixed, the report is a sighting
          on the most recent of those.
        - Otherwise the most recent decides: declined, a sighting on it;
          fixed or closed by hand, a new finding that names it (it came back).

        ``(None, False)``: no match.
        """

        matches = self.store.findings_matching(project_id, key)
        if not matches:
            return None, False
        wanted = [m.duplicate_of for m in matches if m.decision == "duplicate" and m.duplicate_of]
        found = self.store.findings_by_ids(wanted) if wanted else {}
        resolved: dict[str, Finding] = {}
        recency: dict[str, int] = {}
        for match in matches:
            original = found.get(match.duplicate_of or "") if match.decision == "duplicate" else None
            chosen = original or match
            resolved.setdefault(chosen.id, chosen)
            # Only a key of a finding that matches the report counts (rule A):
            # an original that does not match is as recent as its newest match.
            made = key_number(match.finding_key)
            recency[chosen.id] = max(recency.get(chosen.id, 0), made)
        candidates = list(resolved.values())
        states = self.store.finding_states(candidates)

        def most_recent(pool: list[Finding]) -> Finding:
            return max(pool, key=lambda f: (recency[f.id], key_number(f.finding_key), f.created_at))

        standing = [f for f in candidates if states[f.id] in _STANDING_STATES]
        if standing:
            return most_recent(standing), True
        latest = most_recent(candidates)
        return latest, states[latest.id] == DECLINED

    def _check_found_at(
        self, project: Project, task: Task | None, run_id: str | None
    ) -> str | None:
        """Check where a finding was found; return the task's key. Inside the transaction."""

        task_key = None
        fresh = None
        if task is not None:
            fresh = self.store.task_by_key(task.project_id, task.task_key) if task.task_key else None
            if fresh is None or fresh.id != task.id:
                raise MutationError(f"Unknown task: {task.task_key or task.id}")
            if fresh.project_id != project.id:
                raise MutationError(f"Task {fresh.task_key} belongs to another project.")
            task_key = fresh.task_key
        if run_id:
            run = self.store.get_run(run_id)
            if run is None:
                raise MutationError(f"Unknown run: {run_id}")
            if run.project_id != project.id:
                raise MutationError(f"Run {run_id} belongs to another project.")
            if fresh is not None and run.task_id != fresh.id:
                raise MutationError(
                    f"Run {run_id} is not one of task {fresh.task_key}'s; give the task it ran for."
                )
        return task_key

    # ── a review's findings, at the merge ────────────────────────────────

    def collect_review_findings(
        self,
        project: Project,
        task_key: str,
        *,
        activity: CollectionActivity | None = None,
        retry: bool = False,
    ) -> CollectedFindings | None:
        """Make findings of a merged task's review, once (ADR-0045 section 2).

        Collects only a task whose merge left a ``review_collections`` row.
        For each review step, the S3 and S4 findings of the approving
        verdict that judged the work that merged (``collectable_verdicts``,
        rule 3) each go through ``report_finding``: an exact repeat is a
        sighting. Every item is collected: one with no line that shows is
        titled ``FALLBACK_REVIEW_TITLE``, and text longer than a field's
        limit is cut, with a note, never refused. The findings, the record
        that they were collected and the Activity line ``activity`` makes
        (rule 4) are one transaction, so a kill part way leaves it waiting,
        and a second collector finds it done.

        The engine (``retry`` False) collects a waiting row, and returns
        ``None`` when there is none. A person's retry (``retry`` True, rule
        2) collects a waiting or a failed one, and is refused for anyone but
        a person, for a task with no such merge, and for a row already
        collected: nothing collected is ever collected again. It records who
        retried it.
        """

        if retry:
            self._require_person_to_collect()
        with self._one_transaction():
            collection = self.store.review_collection(project.id, task_key)
            if retry:
                self._require_collectable(project, task_key, collection)
            elif collection is None or not collection.waiting:
                return None
            assert collection is not None
            task = self.store.task_by_key(project.id, task_key)
            results: list[ReportedFinding] = []
            # The findings are the review's, whoever collects them: a person's
            # retry reports them as the merge step would, through the
            # person's surface, and the row records who retried.
            reporter = (
                type(self)(self.store, via=self.via, actor=self.actor, role=_COLLECTOR_ROLE, now=self._now)
                if retry
                else self
            )
            if task is not None:
                runs = self.store.list_runs(task_id=task.id)
                for run in collectable_verdicts(
                    runs, merged_at=collection.merged_at, task_created_at=task.created_at
                ):
                    for severity, text in review_items(run):
                        results.append(
                            reporter.report_finding(
                                project,
                                title=review_title(text),
                                match_text=review_match_text(text),
                                severity=severity,
                                detail=cut_to_limit("detail", text)
                                or "The review gave this finding no text.",
                                evidence=cut_to_limit(
                                    "evidence",
                                    f"The {run.workflow_step} step's approving verdict "
                                    f"({run.role_id}, run {run.id}).",
                                ),
                                source="review",
                                reported_by=run.role_id,
                                found_task=task,
                                found_run_id=run.id,
                                found_commit=run.commit_sha,
                            )
                        )
            retried_by = (self.actor or "person") if retry else None
            collected = CollectedFindings(
                task_key=task_key,
                results=tuple(results),
                retried_by=retried_by,
                task_deleted=task is None,
            )
            if not self.store.mark_review_collected(
                project.id,
                task_key,
                at=self._now().isoformat(),
                reported=collected.reported,
                sighted=collected.sighted,
                by=retried_by,
                after_failure=retry,
            ):
                raise MutationError(f"{task_key}'s review findings were already collected.")
            if activity is not None:
                event = activity(collection, collected)
                if event is not None:
                    self.store.save_event(event)
                    collected = replace(collected, activity=event)
        return collected

    def record_review_collection_failed(
        self,
        project: Project,
        task_key: str,
        error: str,
        *,
        activity: Callable[[ReviewCollection], Event | None] | None = None,
    ) -> Event | None:
        """Record why a task's review findings could not be collected, with its Activity line.

        One transaction: the row is marked failed and the line written, or
        neither (the row then stays waiting, and the next start tries again).
        A row already collected or failed is left as it is, and nothing is
        written. Returns the line written, if any. It is not tried again by
        itself; a person retries it (``collect_review_findings`` with
        ``retry``).
        """

        with self._one_transaction():
            collection = self.store.review_collection(project.id, task_key)
            if collection is None or not collection.waiting:
                return None
            if not self.store.mark_review_collection_failed(
                project.id, task_key, at=self._now().isoformat(), error=error
            ):
                return None
            event = activity(collection) if activity is not None else None
            if event is not None:
                self.store.save_event(event)
        return event

    def _require_person_to_collect(self) -> None:
        if not self.acting_as_person():
            who = self.actor or self.role
            raise MutationError(
                "Only a person may retry collecting a review's findings (ADR-0045 section 2); "
                f"{who} ({self.role}, via {self.via}) may not."
            )

    def _require_collectable(
        self, project: Project, task_key: str, collection: ReviewCollection | None
    ) -> None:
        """Refuse a retry with nothing to collect. Inside the transaction."""

        if collection is None:
            task = self.store.task_by_key(project.id, task_key)
            if task is None:
                raise MutationError(f"Unknown task: {task_key}")
            raise MutationError(
                f"{task_key} has no merge whose review findings are to be collected: "
                "they are collected at a task's first merge (ADR-0045 section 2)."
            )
        if collection.collected:
            who = f" by {collection.collected_by}" if collection.collected_by else ""
            raise MutationError(
                f"{task_key}'s review findings were already collected "
                f"({collection.collected_at}{who}); they are never collected twice."
            )

    # ── a person's decisions ─────────────────────────────────────────────

    def correct_severity(self, finding: Finding, severity: str) -> Finding:
        """Correct a finding's severity; its event keeps both values."""

        self._require_person("correct the severity of")
        clean = _severity(severity)
        with self._one_transaction():
            self._refresh(finding)
            if clean == finding.severity:
                raise MutationError(f"{finding.finding_key} is already {clean}.")
            previous = finding.severity
            finding.severity = clean
            self.store.save_finding(finding)
            self._finding_event(
                finding, "finding.severity_corrected", from_severity=previous, to_severity=clean
            )
        return finding

    def accept_findings(
        self,
        findings: Sequence[Finding],
        *,
        title: str | None = None,
        labels: object = None,
    ) -> AcceptedFindings:
        """Accept findings of one project into one new ``fix`` task.

        All or none: a refusal of any finding leaves no task and no
        decision. The new task is already accepted (ADR-0028), names its
        findings, and has, per finding, the criteria that the defect no
        longer occurs and that a check failing without the fix passes with
        it.

        Findings are never attached to an existing task (rule 1): the text
        copied into a task somebody else wrote was lost by a save from an
        older copy, could skip its planner, and merged its plain criteria
        into one. There is no parameter for it; attaching is to be designed
        again without copying text.
        """

        self._require_person("accept", may_be_proposed=True)
        if not findings:
            raise MutationError("Name at least one finding to accept.")
        seen: set[str] = set()
        for finding in findings:
            if finding.id in seen:
                raise MutationError(f"{finding.finding_key} is named twice.")
            seen.add(finding.id)
        project_id = findings[0].project_id
        if any(finding.project_id != project_id for finding in findings):
            raise MutationError("Findings accepted together must belong to one project.")
        project = self.store.get_project(project_id)
        if project is None:
            raise MutationError(f"Project not found: {project_id}")

        with self._one_transaction():
            for finding in findings:
                self._refresh(finding)
            states = self.store.finding_states(list(findings))
            for finding in findings:
                self._require_decidable(finding, states[finding.id], "accepted")
            ordered = _in_key_order(findings)
            criteria, notes = self._criteria_with_checks(ordered)
            task = self.file_task(
                project,
                title=(title or "").strip() or fix_title(ordered),
                task_type="fix",
                description=description_for(ordered),
                acceptance_criteria=criteria,
                labels=labels,
                created_by=self.actor or "human",
                responsible=self._responsible_for_fix(project, ordered),
                accept=True,
                event_payload={"findings": [f.finding_key for f in ordered]},
            ).task
            now = self._now().isoformat()
            for finding in findings:
                previous_task = finding.task_key if finding.decision == "accepted" else None
                finding.decision = "accepted"
                finding.task_key = task.task_key
                finding.duplicate_of = None
                finding.decline_reason = None
                finding.decided_by = self.actor
                finding.decided_at = now
                self.store.save_finding(finding)
                self._finding_event(
                    finding,
                    "finding.accepted",
                    task_key=task.task_key,
                    new_task=True,
                    previous_task_key=previous_task,
                )
        return AcceptedFindings(task=task, findings=tuple(findings), notes=tuple(notes))

    def _criteria_with_checks(self, ordered: Sequence[Finding]) -> tuple[str, list[str]]:
        """The new task's criteria: the fix's, and each escape's missing check (section 5).

        Only a finding that is an escape now adds its check, and only at the
        time it is accepted: a finding that becomes an escape later does not
        change the criteria of the task it was accepted into. ``notes`` say,
        for each finding that names an introducing task, what was done.
        """

        lines = [criteria_for(list(ordered))]
        notes: list[str] = []
        named = [finding for finding in ordered if finding.introduced_by]
        facts = self.store.escape_facts(named)
        for finding in named:
            status = escape_status(finding, facts[finding.id])
            if not status.is_escape:
                notes.append(
                    f"{finding.finding_key} is not counted as an escape ({status.reason}), "
                    "so its missing check is not a criterion."
                )
                continue
            criterion = escape_criterion(finding)
            if criterion is None:
                notes.append(
                    f"{finding.finding_key} is an escape but names no missing check, so the "
                    "task has no criterion for one."
                )
                continue
            lines.append(criterion)
            notes.append(f"{finding.finding_key}'s missing check is a criterion of the new task.")
        return "\n".join(lines), notes

    def mark_duplicate(self, finding: Finding, of: Finding) -> Finding:
        """Mark ``finding`` as a repeat of ``of`` (ADR-0045 section 3's chain rule).

        A duplicate always names a finding that is not itself a duplicate:
        naming one names the finding it repeats, and the findings that
        pointed to ``finding`` move to the same original. A finding cannot
        repeat itself, or a finding of another project.
        """

        self._require_person("mark as a duplicate")
        if of.project_id != finding.project_id:
            raise MutationError(
                f"{of.finding_key} belongs to another project; a duplicate names a finding "
                "of its own project."
            )
        with self._one_transaction():
            self._refresh(finding)
            self._refresh(of)
            named = of
            if of.decision == "duplicate" and of.duplicate_of:
                original = self.store.get_finding(of.duplicate_of)
                if original is not None:
                    of = original
            if of.id == finding.id:
                raise MutationError(f"{finding.finding_key} cannot be a duplicate of itself.")
            state = self.store.finding_states([finding])[finding.id]
            self._require_decidable(finding, state, "marked a duplicate")
            now = self._now().isoformat()
            previous_task = finding.task_key if finding.decision == "accepted" else None
            finding.decision = "duplicate"
            finding.duplicate_of = of.id
            finding.task_key = None
            finding.decline_reason = None
            finding.decided_by = self.actor
            finding.decided_at = now
            self.store.save_finding(finding)
            self._finding_event(
                finding,
                "finding.marked_duplicate",
                duplicate_of=of.id,
                duplicate_of_key=of.finding_key,
                named=named.finding_key if named.id != of.id else None,
                previous_task_key=previous_task,
            )
            moved_list = list(self.store.duplicates_of(finding.id))
            for moved in moved_list:
                moved.duplicate_of = of.id
                self.store.save_finding(moved)
                self._finding_event(
                    moved,
                    "finding.duplicate_moved",
                    from_finding=finding.finding_key,
                    duplicate_of=of.id,
                    duplicate_of_key=of.finding_key,
                )
            self._end_notes_for_closed_findings([finding, *moved_list])  # type: ignore[attr-defined]
        return finding

    def decline_finding(self, finding: Finding, reason: str) -> Finding:
        """Decline a finding, with the reason. A repeat of it stays declined."""

        self._require_person("decline", may_be_proposed=True)
        clean = (reason or "").strip()
        if not clean:
            raise MutationError("Say why the finding is declined.")
        with self._one_transaction():
            self._refresh(finding)
            state = self.store.finding_states([finding])[finding.id]
            self._require_decidable(finding, state, "declined")
            previous_task = finding.task_key if finding.decision == "accepted" else None
            finding.decision = "declined"
            finding.decline_reason = clean
            finding.task_key = None
            finding.duplicate_of = None
            finding.decided_by = self.actor
            finding.decided_at = self._now().isoformat()
            self.store.save_finding(finding)
            self._finding_event(
                finding, "finding.declined", reason=clean, previous_task_key=previous_task
            )
            self._end_notes_for_closed_findings([finding])  # type: ignore[attr-defined]
        return finding

    def undo_finding_decision(self, finding: Finding) -> Finding:
        """Take a decision back: the finding is undecided again. Its task is left alone."""

        self._require_person("undo the decision on")
        with self._one_transaction():
            self._refresh(finding)
            if finding.decision is None:
                raise MutationError(f"{finding.finding_key} has no decision to undo.")
            undone = {
                "decision": finding.decision,
                "task_key": finding.task_key,
                "duplicate_of": finding.duplicate_of,
                "reason": finding.decline_reason,
                "decided_by": finding.decided_by,
                "decided_at": finding.decided_at,
            }
            finding.decision = None
            finding.task_key = None
            finding.duplicate_of = None
            finding.decline_reason = None
            finding.decided_by = None
            finding.decided_at = None
            self.store.save_finding(finding)
            self._finding_event(
                finding,
                "finding.decision_undone",
                undone={key: value for key, value in undone.items() if value is not None},
            )
        return finding

    # ── the escape log (ADR-0045 section 5) ──────────────────────────────

    def set_escape(
        self,
        finding: Finding,
        *,
        introduced_by: object = UNSET,
        missed_by: object = UNSET,
        missing_check: object = UNSET,
    ) -> EscapeSet:
        """Set what let a defect through: the task that did, the check that missed it, the check to add.

        Any of the three; ``None`` or an empty text clears one that is left
        out of the call as ``UNSET`` stays. ``introduced_by`` is a task key
        of the finding's project: a task that exists, or one deleted whose
        merges are still recorded. Setting it on a finding that is not an
        escape is allowed; the result says why it is not one. A finding
        already accepted keeps its task's criteria: they are not rewritten.
        """

        self._require_person("set what let a defect through on")
        if all(value is UNSET for value in (introduced_by, missed_by, missing_check)):
            raise MutationError("Give at least one of introduced-by, missed-by or missing-check.")
        project = self.store.get_project(finding.project_id)
        if project is None:
            raise MutationError(f"Project not found: {finding.project_id}")
        with self._one_transaction():
            self._refresh(finding)
            self._set_escape(
                project,
                finding,
                introduced_by=introduced_by,
                missed_by=missed_by,
                missing_check=missing_check,
            )
            facts = self.store.escape_facts([finding]).get(finding.id)
        return self._escape_set(finding, facts)

    def _escape_set(self, finding: Finding, facts) -> EscapeSet:
        status = escape_status(finding, facts or EscapeFacts())
        notes: list[str] = []
        if finding.introduced_by and not status.is_escape:
            notes.append(f"{finding.finding_key} is not an escape: {status.reason}.")
        if finding.decision == "accepted" and finding.introduced_by:
            notes.append(
                f"{finding.finding_key} was accepted into {finding.task_key} already; that "
                "task's criteria are not changed, whatever is set here. A missing check "
                "becomes a criterion only when an escape is accepted."
            )
        return EscapeSet(finding=finding, status=status, notes=tuple(notes))

    def _set_escape(
        self,
        project: Project,
        finding: Finding,
        *,
        introduced_by: object,
        missed_by: object,
        missing_check: object,
    ) -> None:
        """Validate and write the escape fields, with an event; inside the caller's transaction."""

        changes: dict[str, object] = {}
        if introduced_by is not UNSET:
            key = one_line(introduced_by if isinstance(introduced_by, str) else "")
            if not key:
                changes.update(introduced_by=None, introduced_built_by=None, introduced_reviewed_by=None)
            else:
                task = self.store.task_by_key(project.id, key)
                if task is None and not self.store.has_task_merges(project.id, key):
                    raise MutationError(
                        f"{key} is not a task of {project.id}, and no merge of a task with that "
                        "key is recorded; introduced-by names a task of the same project."
                    )
                built, reviewed = (
                    task_roles(self.store.list_runs(task_id=task.id)) if task is not None else (None, None)
                )
                changes.update(
                    introduced_by=key, introduced_built_by=built, introduced_reviewed_by=reviewed
                )
        if missed_by is not UNSET:
            clean = (missed_by if isinstance(missed_by, str) else "").strip().lower()
            if clean and clean not in MISSED_BY:
                raise MutationError(
                    f"Unknown missed-by {missed_by!r}; expected one of: {', '.join(MISSED_BY)}."
                )
            changes["missed_by"] = clean or None
        if missing_check is not UNSET:
            text = missing_check if isinstance(missing_check, str) else ""
            reason = too_long("missing_check", text)
            if reason:
                raise MutationError(f"Refused: {reason}.")
            line = one_line(text)
            if line and not has_visible(line):
                raise MutationError("The missing check needs something visible in it.")
            changes["missing_check"] = line or None
        before = {name: getattr(finding, name) for name in changes}
        if all(before[name] == value for name, value in changes.items()):
            return
        for name, value in changes.items():
            setattr(finding, name, value)
        self.store.save_finding(finding)
        self._finding_event(
            finding,
            "finding.escape_set",
            changed={name: {"from": before[name], "to": value} for name, value in changes.items()
                     if name in ("introduced_by", "missed_by", "missing_check")},
        )

    def record_check_added(
        self,
        finding: Finding,
        *,
        path: str | None = None,
        task_key: str | None = None,
        note: str | None = None,
    ) -> Finding:
        """Record that the missing check was added (section 5), one of two ways.

        Verified: ``path`` and ``task_key``. Some recorded merge of that task
        (``task_merges``, any of them) must have added or modified the path,
        judged from git between the default branch's commit before the merge
        and the merge's commit, and the path must exist on the default branch
        now. A merge with no commit, or none before it (``target_before`` can
        be null), cannot be verified from. Refused, saying which failed, and
        never guessed when git cannot answer.

        A person's word: no path and no task, a ``note`` (required), for a
        check outside the repository. It is shown as a person's word.
        """

        self._require_person("record a check as added on")
        project = self.store.get_project(finding.project_id)
        if project is None:
            raise MutationError(f"Project not found: {finding.project_id}")
        key = finding.finding_key
        if not finding.introduced_by:
            raise MutationError(
                f"{key} names no task that let it in; set introduced-by first (a check is "
                "recorded for an escape)."
            )
        clean_note = (note or "").strip()
        reason = too_long("note", clean_note)
        if reason:
            raise MutationError(f"Refused: {reason}.")
        verified = path is not None or task_key is not None
        commit: str | None = None
        clean_path: str | None = None
        check_task: str | None = None
        if verified:
            if not (path or "").strip() or not (task_key or "").strip():
                raise MutationError(
                    "A verified check needs both a path and the task that added it. For a check "
                    "outside the repository, give a note alone (a person's word)."
                )
            clean_path, why = clean_check_path(path)
            if clean_path is None:
                raise MutationError(f"Refused: {why}.")
            check_task = (task_key or "").strip()
            merges = self.store.task_merges(project.id, check_task)
            if merges:
                reported = parse_time(finding.created_at)
                eligible = [
                    merge
                    for merge in merges
                    if (merged := parse_time(merge.merged_at)) is not None
                    and reported is not None
                    and merged > reported
                ]
                if not eligible:
                    raise MutationError(
                        f"Refused: the check at {clean_path} is not verified. "
                        f"{check_task} has no merge recorded strictly after {key} was reported "
                        f"({finding.created_at}). If it cannot be verified from git, record it "
                        "as a person's word with --note."
                    )
                merges = eligible
            result = verify_check(
                project.repo_path, project.default_branch, merges, clean_path, task_key=check_task
            )
            if not result.ok:
                raise MutationError(
                    f"Refused: the check at {clean_path} is not verified. "
                    + " ".join(result.reasons)
                    + " If it cannot be verified from git, record it as a person's word with --note."
                )
            commit = result.commit
        elif not clean_note:
            raise MutationError(
                "A check recorded as a person's word needs a note saying what was added and where."
            )
        with self._one_transaction():
            self._refresh(finding)
            if not finding.introduced_by:
                raise MutationError(f"{key} no longer names a task that let it in.")
            finding.check_kind = CHECK_VERIFIED if verified else CHECK_PERSON
            finding.check_path = clean_path
            finding.check_task_key = check_task
            finding.check_commit = commit
            finding.check_note = clean_note or None
            finding.check_added_by = self.actor
            finding.check_added_at = self._now().isoformat()
            self.store.save_finding(finding)
            self._finding_event(
                finding,
                "finding.check_added",
                kind=finding.check_kind,
                path=clean_path,
                check_task_key=check_task,
                commit=commit,
                note=clean_note or None,
            )
        return finding

    def clear_check_added(self, finding: Finding) -> Finding:
        """Take a recorded check back: the escape waits for its check again."""

        self._require_person("clear the recorded check of")
        with self._one_transaction():
            self._refresh(finding)
            if finding.check_kind is None:
                raise MutationError(f"{finding.finding_key} has no recorded check to clear.")
            previous = finding.check_kind
            for name in (
                "check_kind", "check_path", "check_task_key", "check_commit",
                "check_note", "check_added_by", "check_added_at",
            ):
                setattr(finding, name, None)
            self.store.save_finding(finding)
            self._finding_event(finding, "finding.check_cleared", kind=previous)
        return finding

    # ── shared ───────────────────────────────────────────────────────────

    def _require_decidable(self, finding: Finding, state: str, verb: str) -> None:
        """Refuse a decision on a finding that already has one standing."""

        key = finding.finding_key
        if finding.decision == "duplicate":
            original = self.store.get_finding(finding.duplicate_of or "")
            named = original.finding_key if original is not None else finding.duplicate_of
            raise MutationError(
                f"{key} is a duplicate of {named}; decide {named}, or undo the duplicate first."
            )
        if state in UNDECIDED_STATES:
            return
        task_name = finding.task_key
        if state == BEING_FIXED:
            why = f"it is already being fixed in {task_name}"
        elif state == FIXED:
            why = f"it is fixed ({task_name} merged)"
        elif state == CLOSED_BY_HAND:
            why = f"it was closed by hand ({task_name})"
        elif state == DECLINED:
            why = "it is declined; undo the decision first"
        else:
            why = f"it is {STATE_WORDS.get(state, state)}"
        raise MutationError(f"{key} cannot be {verb}: {why}.")

    def _refresh(self, finding: Finding) -> Finding:
        """Bring ``finding`` up to date with its row, inside the change's transaction.

        A decision is checked against what is stored now, not against a copy
        read before another decision landed; the caller's object is updated
        in place, so it shows the result.
        """

        fresh = self.store.get_finding(finding.id)
        if fresh is None:
            raise MutationError(f"Finding not found: {finding.finding_key or finding.id}")
        for name in Finding.__slots__:
            setattr(finding, name, getattr(fresh, name))
        return finding

    def _finding_event(self, finding: Finding, event_type: str, **payload: object) -> Event:
        """Record a change to a finding, saying who made it and through which surface."""

        now = self._now()
        stamp = f"{now.strftime('%Y%m%d%H%M%S%f')}-{uuid4().hex[:8]}"
        event = Event(
            id=f"evt-{event_type.replace('.', '-')}-{stamp}",
            run_id=None,
            task_id=None,
            project_id=finding.project_id,
            event_type=event_type,
            role_id=self.role,
            timestamp=now.isoformat(),
            finding_id=finding.id,
            payload={
                "finding_key": finding.finding_key,
                "via": self.via,
                "by": self.actor,
                **({"proposal_id": self.proposal_id} if self.proposal_id else {}),
                **{key: value for key, value in payload.items() if value is not None},
            },
        )
        self.store.save_event(event)
        return event


def _severity(value: str) -> str:
    clean = (value or "").strip().upper()
    if clean not in SEVERITIES:
        raise MutationError(
            f"Unknown severity {value!r}; expected one of: {', '.join(SEVERITIES)}."
        )
    return clean


def _in_key_order(findings: Sequence[Finding]) -> list[Finding]:
    return sorted(findings, key=lambda f: (key_number(f.finding_key), f.created_at))


def fix_title(findings: Sequence[Finding]) -> str:
    """What the task that fixes ``findings`` is called when nobody says: the finding's own title, or how many it fixes."""

    if len(findings) == 1:
        return f"Fix {findings[0].finding_key}: {findings[0].title}"
    keys = ", ".join(finding.finding_key for finding in _in_key_order(findings))
    return f"Fix {len(findings)} findings: {keys}"
