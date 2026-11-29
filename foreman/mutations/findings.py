"""Findings (ADR-0045): reporting one, and a person's decisions on it.

Reporting is open to agents, reviews and people; an exact repeat is a
sighting on the finding already there (section 4). Every other change is a
decision, and only a person may take one (section 6): an agent, the engine,
the manager (a session's command or a proposal) and another system are
refused here, whatever surface they came through.

Each operation is one transaction: accepting several findings into a new
task makes the task and every decision, or nothing.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from ..domain.findings import (
    BEING_FIXED,
    CLOSED_BY_HAND,
    DECLINED,
    FINDING_SOURCES,
    FIXED,
    RESOLVED_STATES,
    SEVERITIES,
    STATE_WORDS,
    UNDECIDED_STATES,
    Finding,
    criteria_for,
    description_for,
    match_key,
)
from ..domain.models import Event, Project, Task
from .base import MutationBase, MutationError

#: Task statuses a finding can be attached to (with no step ever run): work not started.
_NOT_STARTED_STATUSES: frozenset[str] = frozenset({"triage", "todo"})

#: Surfaces that are never a person, whatever role they carry.
_NOT_A_PERSON_VIA: frozenset[str] = frozenset({"engine", "policy"})


@dataclass(frozen=True)
class ReportedFinding:
    """Where a report landed: a new finding, or a sighting on one already there.

    ``sighting`` is True for an exact repeat recorded on ``finding``.
    ``came_back`` is the fixed (or closed by hand) finding a new one repeats.
    """

    finding: Finding
    sighting: bool = False
    came_back: Finding | None = None


@dataclass(frozen=True)
class AcceptedFindings:
    """Findings accepted into one task, and whether that task was made for them."""

    task: Task
    findings: tuple[Finding, ...]
    created_task: bool


class FindingMutations(MutationBase):
    """Reporting findings, and a person's decisions on them."""

    # ── who may ──────────────────────────────────────────────────────────

    def acting_as_person(self) -> bool:
        """True when this change is a person's own, not an agent's, the engine's or the manager's."""

        return (
            self.role == "human"
            and self.via not in _NOT_A_PERSON_VIA
            and self.proposal_id is None
            and not (self.actor or "").startswith("agent:")
        )

    def _require_person(self, verb: str) -> None:
        if self.proposal_id is not None:
            raise MutationError(
                f"A manager's proposal cannot {verb} a finding: a person decides findings "
                "(ADR-0045 section 6)."
            )
        if not self.acting_as_person():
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
    ) -> ReportedFinding:
        """Record a finding, or a sighting of one already there (ADR-0045 section 4).

        An exact repeat (same project, path without its line, title evened
        out) is a sighting on a matching finding that still stands (each
        match taken as the finding it repeats; see ``_repeated``). A sighting
        never changes a decision. Only when every match is fixed or closed
        by hand is the report a new finding, naming the newest of them as
        the one that came back.

        ``found_task`` is the task it was found at, recorded by its key; a
        run given with it must be one of that task's.
        """

        clean_title = (title or "").strip()
        if not clean_title:
            raise MutationError("A finding needs a title.")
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
        clean_path = (path or "").strip() or None
        key = match_key(clean_path, clean_title)
        reporter = (reported_by or self.actor or self.role or "").strip() or "unknown"
        found_at = {
            "source": source,
            "reported_by": reporter,
            "severity": clean_severity,
            "found_run_id": found_run_id,
            "found_commit": found_commit,
        }

        with self._one_transaction():
            found_task_key = self._check_found_at(project, found_task, found_run_id)
            found_at["found_task_key"] = found_task_key
            repeated, standing = self._repeated(project.id, key)
            came_back: Finding | None = None
            if repeated is not None:
                if standing:
                    self._finding_event(
                        repeated,
                        "finding.sighted",
                        title=clean_title,
                        path=clean_path,
                        detail=(detail or "").strip() or None,
                        evidence=(evidence or "").strip() or None,
                        **found_at,
                    )
                    return ReportedFinding(finding=repeated, sighting=True)
                came_back = repeated
            now = self._now().isoformat()
            finding = self.store.save_finding(
                Finding(
                    id=f"finding-{uuid4().hex[:12]}",
                    project_id=project.id,
                    finding_key="",
                    title=clean_title,
                    detail=(detail or "").strip() or None,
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
        return ReportedFinding(finding=finding, came_back=came_back)

    def _repeated(self, project_id: str, key: str) -> tuple[Finding | None, bool]:
        """The finding an exact repeat lands on, and whether it still stands (rule F).

        Every match is taken as the finding it repeats. When any of them is
        neither fixed nor closed by hand, the repeat is a sighting on it:
        open (or open again) and being fixed before declined, then the
        newest. Only when all of them are fixed or closed by hand is it a new
        finding, which names the newest of them. ``(None, False)``: no match.
        """

        matches = self.store.findings_matching(project_id, key)
        if not matches:
            return None, False
        originals: dict[str, Finding] = {}
        missing = [m.duplicate_of for m in matches if m.decision == "duplicate" and m.duplicate_of]
        found = self.store.findings_by_ids(missing) if missing else {}
        for match in matches:
            original = found.get(match.duplicate_of or "") if match.decision == "duplicate" else None
            chosen = original or match
            originals.setdefault(chosen.id, chosen)
        candidates = list(originals.values())
        states = self.store.finding_states(candidates)

        def newest_first(finding: Finding) -> tuple[str, str]:
            return (finding.created_at, finding.finding_key)

        standing = [f for f in candidates if states[f.id] not in RESOLVED_STATES]
        if standing:
            undeclined = [f for f in standing if states[f.id] != DECLINED]
            pool = undeclined or standing
            return max(pool, key=newest_first), True
        return max(candidates, key=newest_first), False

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
        task: Task | None = None,
        title: str | None = None,
        labels: object = None,
    ) -> AcceptedFindings:
        """Accept findings of one project into one new ``fix`` task, or one that has not started.

        All or none: a refusal of any finding leaves no task and no
        decision. A new task is already accepted (ADR-0028), names its
        findings, and has, per finding, the criteria that the defect no
        longer occurs and that a check failing without the fix passes with
        it. ``title`` and ``labels`` are for a new task only.

        ``task`` is a task in ``triage`` or ``todo`` that has never run a
        step and no engine holds (rule B). It is read again and checked
        inside the transaction, never trusted from the caller's copy, and in
        the same transaction its description names each finding and its
        criteria gain each finding's, exactly as a new task's would: its
        agents are told what they now have to fix.
        """

        self._require_person("accept")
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
        if task is not None:
            if title or labels:
                raise MutationError(
                    "A title and labels are for a new task; edit an existing task with "
                    "`foreman task edit`."
                )
        project = self.store.get_project(project_id)
        if project is None:
            raise MutationError(f"Project not found: {project_id}")

        with self._one_transaction():
            for finding in findings:
                self._refresh(finding)
            states = self.store.finding_states(list(findings))
            for finding in findings:
                self._require_decidable(finding, states[finding.id], "accepted")
            created = task is None
            ordered = sorted(findings, key=lambda f: (f.created_at, f.finding_key))
            if task is None:
                filed = self.file_task(
                    project,
                    title=(title or "").strip() or _fix_title(ordered),
                    task_type="fix",
                    description=description_for(ordered),
                    acceptance_criteria=criteria_for(ordered),
                    labels=labels,
                    created_by=self.actor or "human",
                    accept=True,
                    event_payload={"findings": [f.finding_key for f in ordered]},
                )
                task = filed.task
            else:
                task = self._attachable(task, project_id)
                description = "\n\n".join(
                    part for part in ((task.description or "").strip(), description_for(ordered)) if part
                )
                criteria = "\n".join(
                    part
                    for part in ((task.acceptance_criteria or "").strip(), criteria_for(ordered))
                    if part
                )
                self.store.set_task_findings_text(task.id, description, criteria)
                task.description, task.acceptance_criteria = description, criteria
                self._audit(
                    task,
                    "human.findings_attached",
                    step="findings",
                    findings=[f.finding_key for f in ordered],
                )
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
                    new_task=True if created else None,
                    previous_task_key=previous_task,
                )
        return AcceptedFindings(task=task, findings=tuple(findings), created_task=created)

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
            for moved in self.store.duplicates_of(finding.id):
                moved.duplicate_of = of.id
                self.store.save_finding(moved)
                self._finding_event(
                    moved,
                    "finding.duplicate_moved",
                    from_finding=finding.finding_key,
                    duplicate_of=of.id,
                    duplicate_of_key=of.finding_key,
                )
        return finding

    def decline_finding(self, finding: Finding, reason: str) -> Finding:
        """Decline a finding, with the reason. A repeat of it stays declined."""

        self._require_person("decline")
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

    # ── shared ───────────────────────────────────────────────────────────

    def _attachable(self, task: Task, project_id: str) -> Task:
        """The task findings are attached to, read again and checked now (rule B)."""

        name = task.task_key or task.id
        fresh = self.store.task_by_key(task.project_id, task.task_key) if task.task_key else None
        if fresh is None or fresh.id != task.id:
            raise MutationError(f"Task {name} no longer exists; accept the findings into a new task.")
        if fresh.project_id != project_id:
            raise MutationError(f"Task {name} belongs to another project.")
        if fresh.status not in _NOT_STARTED_STATUSES or self.store.task_has_started(fresh.id):
            raise MutationError(
                f"Task {name} has started ({fresh.status}); findings are attached only to a "
                "task that has not started, so its agents are told of them. Accept them into "
                "a new task instead."
            )
        return fresh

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

    @contextmanager
    def _one_transaction(self) -> Iterator[None]:
        """One transaction for the whole change, or the one a caller already holds."""

        if getattr(self.store._connection, "_atomic", False):
            yield
            return
        with self.store.atomic():
            yield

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


def _fix_title(findings: Sequence[Finding]) -> str:
    """The new task's title: the finding's own, or how many it fixes."""

    if len(findings) == 1:
        return f"Fix {findings[0].finding_key}: {findings[0].title}"
    keys = ", ".join(finding.finding_key for finding in findings)
    return f"Fix {len(findings)} findings: {keys}"
