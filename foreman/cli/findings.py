"""`foreman finding`: report, list, show, and a person's decisions (ADR-0045)."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ..domain.escapes import MISSED_BY, MISSED_BY_WORDS
from ..domain.findings import FINDING_STATES, SEVERITIES, STATE_WORDS, Finding
from ..mutations import MutationError
from ..mutations.findings import UNSET
from ..services.errors import ActionFailedError, InvalidRequestError, NotFoundError
from ..services.findings import (
    FINDINGS_PAGE_LIMIT,
    FindingQueryError,
    read_finding,
    read_findings,
    resolve_finding,
    retry_review_collection,
)
from ..services.escapes import read_escapes, review_findings_of_task
from ..store import ForemanStore
from .common import (
    DB_OPTION_NOTE,
    add_db_option,
    add_json_option,
    cli_mutations,
    print_json,
    print_lines,
    resolve_db_path_or_print,
    resolve_project_or_print,
    resolve_task_or_print,
    set_handler,
    truncate_text,
)
from .remote import ServerRefused, api_call_or_print, print_api_error, quote_segment, resolve_api_client


def _resolve_finding_project(client: Any, ref: str, explicit_project: str | None) -> str | None:
    """Resolve which project owns ``ref`` over the API when ``--project`` is omitted."""

    if explicit_project:
        return explicit_project
    listing = api_call_or_print(lambda: client.get("/projects"))
    if listing is None:
        return None
    projects = [row["id"] for row in listing.get("projects") or []]
    if len(projects) == 1:
        return projects[0]
    found: list[str] = []
    for project_id in projects:
        try:
            client.get(f"/projects/{quote_segment(project_id)}/findings/{quote_segment(ref)}")
        except ServerRefused as exc:
            if exc.status == 404:
                continue
            print_api_error(exc)
            return None
        found.append(project_id)
    if len(found) == 1:
        return found[0]
    if len(found) > 1:
        print(
            f"Finding {ref} matches several projects ({', '.join(found)}); say which with --project.",
            file=sys.stderr,
        )
        return None
    print(f"Finding not found: {ref}", file=sys.stderr)
    return None


def _split(values: list[str]) -> list[str]:
    return [piece for value in values for piece in (p.strip() for p in value.split(",")) if piece]


def _finding_or_print(store: ForemanStore, ref: str, project_id: str | None) -> Finding | None:
    try:
        return resolve_finding(store, ref, project_id=project_id)
    except (NotFoundError, InvalidRequestError) as exc:
        print(str(exc), file=sys.stderr)
        return None


def _task_name(task: dict[str, Any] | None) -> str:
    if task is None:
        return "none"
    if not task["exists"]:
        return f"{task['task_key']} (deleted)"
    return f"{task['task_key'] or task['id']} | {task['title']} | {task['status']}"


def _task_key_or_print(store: ForemanStore, ref: str, project_id: str) -> str | None:
    """A task of the project as its key; a deleted task's key counts while its merges are kept."""

    text = ref.strip()
    task = store.task_by_key(project_id, text) or store.get_task(text)
    if task is not None and task.project_id == project_id and task.task_key:
        return task.task_key
    if text and store.has_task_merges(project_id, text):
        return text
    print(f"Unknown task in {project_id}: {ref}", file=sys.stderr)
    return None


def _escape_lines(finding: dict[str, Any]) -> list[str]:
    """What a finding shows of the escape log: what a person said and what is worked out."""

    escape = finding["escape"]
    if not (escape["introduced_by"] or escape["missed_by"] or escape["missing_check"]):
        return []
    lines: list[str] = []
    if escape["introduced_by"]:
        lines.append(f"Let in by: {escape['introduced_by']}")
        if not escape["counted"]:
            lines.append(f"Escape: not counted (the finding is {finding['state_words']})")
        elif escape["kind"] == "escape":
            lines.append(
                "Escape: closed"
                if escape["closed"]
                else "Escape: open, waiting for " + " and ".join(
                    {"fix": "the fix", "check": "the check"}[w] for w in escape["waits_for"]
                )
            )
        elif escape["kind"] == "cannot_tell":
            lines.append(f"Escape: cannot tell yet: {escape['reason']}")
        else:
            lines.append(f"Escape: no, {escape['reason']}")
    if escape["missed_by"]:
        lines.append(f"Missed by: {escape['missed_by']} ({escape['missed_by_words']})")
    if escape["missing_check"]:
        lines.append(f"Missing check: {escape['missing_check']}")
    if escape["check"] is not None:
        lines.append(f"Check added: {escape['check']['words']}")
    return lines


def _review_lines(reviews: dict[str, Any]) -> list[str]:
    """Every finding of every review of a task: for a person to see whether one caught the defect."""

    key = reviews["task_key"]
    if not reviews["task_exists"]:
        return [f"{key} is deleted, and its reviews went with it: nothing to read."]
    if not reviews["reviews"]:
        if reviews.get("reviews_pruned"):
            return [f"{key}'s reviews were pruned by retention: nothing left to read."]
        return [f"{key} has no review verdict recorded."]
    lines = [
        f"Every finding of every review of {key}, at every severity. Read them: if one "
        "already caught this defect, it is not an escape, and Foreman does not decide by "
        "matching words."
    ]
    if reviews.get("reviews_pruned"):
        lines.append("Note: earlier review verdicts for this task were pruned by retention.")
    for review in reviews["reviews"]:
        refused = " (refused by Foreman)" if review["refused"] else ""
        lines.append(
            f"  {review['step']} by {review['role']}: {review['decision']}{refused} "
            f"| run {review['run_id']}"
        )
        if not review["findings"]:
            lines.append("    no findings")
        for entry in review["findings"]:
            lines.append(f"    [{entry['severity'] or '?'}] {truncate_text(entry['finding'], limit=300)}")
    return lines


def _summary(finding: dict[str, Any]) -> str:
    """One line of a list: key, severity, state, title, and where it stands."""

    parts = [
        finding["finding_key"],
        finding["severity"],
        finding["state_words"],
        truncate_text(finding["title"]),
    ]
    if finding["task"] is not None:
        parts.append(f"task {finding['task']['task_key'] or finding['task']['id']}")
    if finding["duplicate_of"] is not None:
        parts.append(f"duplicate of {finding['duplicate_of']['finding_key']}")
    if finding["sightings"]:
        parts.append(f"seen again {finding['sightings']}x")
    if finding["escape"]["is_escape"]:
        parts.append("escape, " + ("closed" if finding["escape"]["closed"] else "open"))
    return " | ".join(parts)


def _detail_lines(finding: dict[str, Any]) -> list[str]:
    """What `show` prints: the report, the decision, its state and its sightings."""

    found = finding["found_at"]
    lines = [
        f"Finding: {finding['finding_key']} | {finding['title']}",
        f"Id: {finding['id']}",
        f"Project: {finding['project_id']}",
        f"Severity: {finding['severity']}",
        f"State: {finding['state_words']}",
        f"Source: {finding['source']} | reported by {finding['reported_by']} | {finding['created_at']}",
    ]
    if finding["path"]:
        lines.append(f"Path: {finding['path']}")
    if found["task"] is not None:
        lines.append(f"Found at task: {_task_name(found['task'])}")
    if found["run_id"]:
        lines.append(f"Found at run: {found['run_id']}")
    if found.get("reviewed_commit"):
        lines.append(f"Reviewed commit: {found['reviewed_commit']}")
    elif found["commit"]:
        lines.append(f"Found at commit: {found['commit']}")
    if finding["came_back_from"] is not None:
        lines.append(f"Came back after: {finding['came_back_from']['finding_key']}")
    if finding["detail"]:
        lines.append(f"Detail: {finding['detail']}")
    if finding["evidence"]:
        lines.append(f"Evidence: {finding['evidence']}")
    lines.extend(_escape_lines(finding))
    decision = finding["decision"] or "none"
    if finding["decision"] == "accepted":
        decision = f"accepted into {_task_name(finding['task'])}"
    elif finding["decision"] == "duplicate":
        decision = f"duplicate of {finding['duplicate_of']['finding_key']}"
    elif finding["decision"] == "declined":
        decision = f"declined: {finding['decline_reason']}"
    if finding["decided_by"]:
        decision += f" (by {finding['decided_by']}, {finding['decided_at']})"
    lines.append(f"Decision: {decision}")
    if finding["duplicates"]:
        lines.append(
            "Duplicates: " + ", ".join(entry["finding_key"] for entry in finding["duplicates"])
        )
    sightings = finding["sighting_list"]
    lines.append(f"Sightings: {len(sightings)}")
    for sighting in sightings:
        where = f" at task {sighting['found_task_key']}" if sighting["found_task_key"] else ""
        if sighting.get("found_commit"):
            where += f" at commit {sighting['found_commit']}"
        lines.append(
            f"  {sighting['timestamp']} | {sighting['source']} | {sighting['reported_by']} | "
            f"{sighting['severity']}{where}"
        )
        if sighting["detail"]:
            lines.append(f"    Detail: {sighting['detail']}")
        if sighting["evidence"]:
            lines.append(f"    Evidence: {sighting['evidence']}")
    return lines


def handle_finding_add(args: argparse.Namespace) -> int:
    """Handle ``foreman finding add``."""

    client = resolve_api_client(args)
    if client is not None:
        body: dict[str, Any] = {
            "title": args.title,
            "severity": args.severity,
            "detail": args.detail,
            "evidence": args.evidence,
            "path": args.path,
            "task": args.task,
            "run_id": args.run,
            "commit": args.commit,
            "introduced_by": args.introduced_by,
            "missed_by": args.missed_by,
            "missing_check": args.missing_check,
        }
        out = api_call_or_print(
            lambda: client.post(f"/projects/{quote_segment(args.project_id)}/findings", body)
        )
        if out is None:
            return 1
        if args.as_json:
            print_json(out)
            return 0
        payload = out["finding"]
        reviews = out.get("reviews_of_introducing_task")
        if out.get("sighting"):
            head = [
                f"Seen again: {payload['finding_key']} | {payload['title']}",
                f"It is the same report (path and title); recorded as a sighting. "
                f"State: {payload['state_words']}.",
            ]
        else:
            head = [f"Reported finding {payload['finding_key']} | {payload['title']}"]
            if out.get("came_back_from"):
                head.append(f"It came back after {out['came_back_from']}, which was fixed.")
        print_lines(
            *head,
            f"Severity: {payload['severity']}",
            f"Id: {payload['id']}",
            *_escape_lines(payload),
            *(_review_lines(reviews) if reviews is not None else []),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        task = None
        if args.task:
            task = resolve_task_or_print(store, args.task, project_id=project.id)
            if task is None:
                return 1
        introduced_by: object = UNSET
        if args.introduced_by:
            introduced_by = _task_key_or_print(store, args.introduced_by, project.id)
            if introduced_by is None:
                return 1
        try:
            reported = cli_mutations(store).report_finding(
                project,
                title=args.title,
                severity=args.severity,
                detail=args.detail,
                evidence=args.evidence,
                path=args.path,
                found_task=task,
                found_run_id=args.run,
                found_commit=args.commit,
                introduced_by=introduced_by,
                missed_by=args.missed_by if args.missed_by is not None else UNSET,
                missing_check=args.missing_check if args.missing_check is not None else UNSET,
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        payload = read_finding(store, reported.finding)
        reviews = (
            review_findings_of_task(store, project.id, reported.finding.introduced_by)
            if reported.finding.introduced_by
            else None
        )

    if args.as_json:
        out_payload: dict[str, Any] = {
            "sighting": reported.sighting,
            "came_back_from": reported.came_back.finding_key if reported.came_back else None,
            "finding": payload,
        }
        if reviews is not None:
            out_payload["reviews_of_introducing_task"] = reviews
        print_json(out_payload)
        return 0
    if reported.sighting:
        head = [
            f"Seen again: {payload['finding_key']} | {payload['title']}",
            f"It is the same report (path and title); recorded as a sighting. "
            f"State: {payload['state_words']}.",
        ]
    else:
        head = [f"Reported finding {payload['finding_key']} | {payload['title']}"]
        if reported.came_back is not None:
            head.append(f"It came back after {reported.came_back.finding_key}, which was fixed.")
    print_lines(
        *head,
        f"Severity: {payload['severity']}",
        f"Id: {payload['id']}",
        *_escape_lines(payload),
        *(_review_lines(reviews) if reviews is not None else []),
    )
    return 0


def handle_finding_list(args: argparse.Namespace) -> int:
    """Handle ``foreman finding list``."""

    client = resolve_api_client(args)
    if client is not None:
        params: dict[str, Any] = {"limit": args.limit, "offset": args.offset}
        states = _split(args.state)
        severities = _split(args.severity)
        if states:
            params["state"] = states
        if severities:
            params["severity"] = severities
        if args.query:
            params["q"] = args.query
        page = api_call_or_print(
            lambda: client.get(f"/projects/{quote_segment(args.project_id)}/findings", params)
        )
        if page is None:
            return 1
        project_id, project_name = args.project_id, page.get("project_name") or args.project_id
    else:
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            project = resolve_project_or_print(store, args.project_id)
            if project is None:
                return 1
            try:
                page = read_findings(
                    store,
                    project,
                    states=_split(args.state),
                    severities=_split(args.severity),
                    query=args.query,
                    limit=args.limit,
                    offset=args.offset,
                )
            except FindingQueryError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            project_id, project_name = project.id, project.name

    if args.as_json:
        print_json(page)
        return 0
    counts = ", ".join(
        f"{STATE_WORDS[state]} {count}" for state, count in page["counts"].items() if count
    )
    lines = [f"Findings: {project_id} | {project_name}", counts or "No findings."]
    if page["total"] == 0 and any(page["counts"].values()):
        lines.append("Nothing matches.")
    lines.extend(f"  {_summary(finding)}" for finding in page["findings"])
    shown = len(page["findings"])
    if page["total"] > args.offset + shown:
        lines.append(
            f"Showing {args.offset + 1}-{args.offset + shown} of {page['total']}; "
            f"use --offset {args.offset + shown} for more."
        )
    print_lines(*lines)
    return 0


def handle_finding_show(args: argparse.Namespace) -> int:
    """Handle ``foreman finding show``."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = _resolve_finding_project(client, args.finding, args.project)
        if project_id is None:
            return 1
        payload = api_call_or_print(
            lambda: client.get(
                f"/projects/{quote_segment(project_id)}/findings/{quote_segment(args.finding)}"
            )
        )
        if payload is None:
            return 1
    else:
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            finding = _finding_or_print(store, args.finding, args.project)
            if finding is None:
                return 1
            payload = read_finding(store, finding)
    if args.as_json:
        print_json(payload)
        return 0
    print_lines(*_detail_lines(payload))
    return 0


def handle_finding_accept(args: argparse.Namespace) -> int:
    """Handle ``foreman finding accept``."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = _resolve_finding_project(client, args.findings[0], args.project)
        if project_id is None:
            return 1
        body: dict[str, Any] = {"findings": list(args.findings)}
        if args.title is not None:
            body["title"] = args.title
        if args.label is not None:
            body["labels"] = list(args.label)
        out = api_call_or_print(
            lambda: client.post(f"/projects/{quote_segment(project_id)}/findings/accept", body)
        )
        if out is None:
            return 1
        if args.as_json:
            print_json(out)
            return 0
        task = out["task"]
        payloads = out["findings"]
        print_lines(
            f"Accepted {len(payloads)} finding(s) into a new fix task, accepted in the backlog",
            f"Task: {task['task_key']} | {task['title']} | {task['id']}",
            *(f"  {_summary(payload)}" for payload in payloads),
            *(out.get("notes") or ()),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        findings = []
        for ref in args.findings:
            finding = _finding_or_print(store, ref, args.project)
            if finding is None:
                return 1
            findings.append(finding)
        try:
            accepted = cli_mutations(store).accept_findings(
                findings, title=args.title, labels=args.label
            )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        payloads = [read_finding(store, finding) for finding in accepted.findings]

    if args.as_json:
        print_json(
            {
                "task": {
                    "id": accepted.task.id,
                    "task_key": accepted.task.task_key,
                    "title": accepted.task.title,
                    "status": accepted.task.status,
                },
                "findings": payloads,
                "notes": list(accepted.notes),
            }
        )
        return 0
    print_lines(
        f"Accepted {len(payloads)} finding(s) into a new fix task, accepted in the backlog",
        f"Task: {accepted.task.task_key} | {accepted.task.title} | {accepted.task.id}",
        *(f"  {_summary(payload)}" for payload in payloads),
        *accepted.notes,
    )
    return 0


def _decide(
    args: argparse.Namespace,
    decide,
    done: str,
    *,
    api_action: tuple[str, dict[str, Any]] | None = None,
) -> int:
    """Resolve one finding, apply one decision to it, and print what it is now."""

    if api_action is not None:
        client = resolve_api_client(args)
        if client is not None:
            project_id = _resolve_finding_project(client, args.finding, args.project)
            if project_id is None:
                return 1
            suffix, body = api_action
            payload = api_call_or_print(
                lambda: client.post(
                    f"/projects/{quote_segment(project_id)}/findings/{quote_segment(args.finding)}/{suffix}",
                    body,
                )
            )
            if payload is None:
                return 1
            if args.as_json:
                print_json(payload)
                return 0
            print_lines(done, f"  {_summary(payload)}")
            return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        finding = _finding_or_print(store, args.finding, args.project)
        if finding is None:
            return 1
        try:
            decide(store, finding)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        payload = read_finding(store, finding)
    if args.as_json:
        print_json(payload)
        return 0
    print_lines(done, f"  {_summary(payload)}")
    return 0


def handle_finding_decline(args: argparse.Namespace) -> int:
    """Handle ``foreman finding decline``."""

    return _decide(
        args,
        lambda store, finding: cli_mutations(store).decline_finding(finding, args.reason),
        "Declined finding. A repeat of it is recorded as a sighting and stays declined.",
        api_action=("decline", {"reason": args.reason}),
    )


def handle_finding_duplicate(args: argparse.Namespace) -> int:
    """Handle ``foreman finding duplicate``."""

    def decide(store: ForemanStore, finding: Finding) -> None:
        try:
            original = resolve_finding(store, args.of, project_id=finding.project_id)
        except (NotFoundError, InvalidRequestError) as exc:
            raise MutationError(str(exc)) from exc
        cli_mutations(store).mark_duplicate(finding, original)

    return _decide(
        args,
        decide,
        "Marked as a duplicate. It has the state of the finding it repeats.",
        api_action=("duplicate", {"of": args.of}),
    )


def handle_finding_severity(args: argparse.Namespace) -> int:
    """Handle ``foreman finding severity``."""

    return _decide(
        args,
        lambda store, finding: cli_mutations(store).correct_severity(finding, args.severity),
        "Corrected the severity. The event keeps both values.",
        api_action=("severity", {"severity": args.severity}),
    )


def handle_finding_undo(args: argparse.Namespace) -> int:
    """Handle ``foreman finding undo``."""

    return _decide(
        args,
        lambda store, finding: cli_mutations(store).undo_finding_decision(finding),
        "Undid the decision. The finding is undecided again; any task is left as it was.",
        api_action=("undo", {}),
    )


def handle_finding_escape(args: argparse.Namespace) -> int:
    """Handle ``foreman finding escape``: set what let a defect through."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = _resolve_finding_project(client, args.finding, args.project)
        if project_id is None:
            return 1
        body: dict[str, Any] = {"clear": list(args.clear or ())}
        if args.introduced_by is not None:
            body["introduced_by"] = args.introduced_by
        if args.missed_by is not None:
            body["missed_by"] = args.missed_by
        if args.missing_check is not None:
            body["missing_check"] = args.missing_check
        out = api_call_or_print(
            lambda: client.post(
                f"/projects/{quote_segment(project_id)}/findings/{quote_segment(args.finding)}/escape",
                body,
            )
        )
        if out is None:
            return 1
        if args.as_json:
            print_json(out)
            return 0
        reviews = out.get("reviews_of_introducing_task")
        print_lines(
            f"Recorded on {out['finding_key']} | {out['title']}",
            *_escape_lines(out),
            *(out.get("notes") or ()),
            *(_review_lines(reviews) if reviews is not None else []),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        finding = _finding_or_print(store, args.finding, args.project)
        if finding is None:
            return 1
        values: dict[str, object] = {
            "introduced_by": UNSET,
            "missed_by": UNSET,
            "missing_check": UNSET,
        }
        if args.introduced_by is not None:
            key = _task_key_or_print(store, args.introduced_by, finding.project_id)
            if key is None:
                return 1
            values["introduced_by"] = key
        if args.missed_by is not None:
            values["missed_by"] = args.missed_by
        if args.missing_check is not None:
            values["missing_check"] = args.missing_check
        for name in args.clear or []:
            values[name] = None
        try:
            done = cli_mutations(store).set_escape(finding, **values)
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        payload = read_finding(store, finding)
        reviews = (
            review_findings_of_task(store, finding.project_id, finding.introduced_by)
            if finding.introduced_by
            else None
        )
    if args.as_json:
        print_json({**payload, "notes": list(done.notes), "reviews_of_introducing_task": reviews})
        return 0
    print_lines(
        f"Recorded on {payload['finding_key']} | {payload['title']}",
        *_escape_lines(payload),
        *done.notes,
        *(_review_lines(reviews) if reviews is not None else []),
    )
    return 0


def handle_finding_check(args: argparse.Namespace) -> int:
    """Handle ``foreman finding check``: record the missing check as added, or take it back."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = _resolve_finding_project(client, args.finding, args.project)
        if project_id is None:
            return 1
        if args.clear:
            payload = api_call_or_print(
                lambda: client.post(
                    f"/projects/{quote_segment(project_id)}/findings/{quote_segment(args.finding)}/check/clear",
                    {},
                )
            )
        else:
            body: dict[str, Any] = {}
            if args.path is not None:
                body["path"] = args.path
            if args.task is not None:
                body["task"] = args.task
            if args.note is not None:
                body["note"] = args.note
            payload = api_call_or_print(
                lambda: client.post(
                    f"/projects/{quote_segment(project_id)}/findings/{quote_segment(args.finding)}/check",
                    body,
                )
            )
        if payload is None:
            return 1
        if args.as_json:
            print_json(payload)
            return 0
        print_lines(
            "Took the recorded check back." if args.clear else "Recorded the check as added.",
            f"  {_summary(payload)}",
            *_escape_lines(payload),
        )
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        finding = _finding_or_print(store, args.finding, args.project)
        if finding is None:
            return 1
        mutations = cli_mutations(store)
        try:
            if args.clear:
                mutations.clear_check_added(finding)
            else:
                task_key = None
                if args.task:
                    task_key = _task_key_or_print(store, args.task, finding.project_id)
                    if task_key is None:
                        return 1
                mutations.record_check_added(
                    finding, path=args.path, task_key=task_key, note=args.note
                )
        except MutationError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        payload = read_finding(store, finding)
    if args.as_json:
        print_json(payload)
        return 0
    print_lines(
        "Took the recorded check back." if args.clear else "Recorded the check as added.",
        f"  {_summary(payload)}",
        *_escape_lines(payload),
    )
    return 0


def handle_finding_escapes(args: argparse.Namespace) -> int:
    """Handle ``foreman finding escapes``: the escape log, open first."""

    client = resolve_api_client(args)
    if client is not None:
        log = api_call_or_print(
            lambda: client.get(f"/projects/{quote_segment(args.project_id)}/findings/escapes")
        )
        if log is None:
            return 1
        project_id, project_name = args.project_id, log.get("project_name") or args.project_id
    else:
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            project = resolve_project_or_print(store, args.project_id)
            if project is None:
                return 1
            log = read_escapes(store, project)
            project_id, project_name = project.id, project.name
    if args.as_json:
        print_json(log)
        return 0
    lines = [f"Escapes: {project_id} | {project_name}"]
    if not (log["escapes"] or log["undetermined"]):
        lines.append("No escapes recorded.")
    else:
        lines.append(f"{log['open']} open, {log['closed']} closed")
    for row in log["escapes"]:
        status = "closed" if row["closed"] else f"open, waiting for {row['waits_for_words']}"
        lines.append(
            f"  {row['finding_key']} | {row['severity']} | {status} | let in by "
            f"{row['introduced_by']} | missed by {row['missed_by'] or 'not named'} | "
            f"{truncate_text(row['title'])}"
        )
        lines.append(f"    finding: {row['state'].replace('_', ' ')}"
                     + (f" (task {row['task_key']})" if row["task_key"] else ""))
        lines.append(f"    missing check: {row['missing_check'] or 'not named'}")
        if row["check"]:
            lines.append(f"    check added: {row['check']}")
    for row in log["undetermined"]:
        lines.append(f"  {row['finding_key']} | cannot tell yet: {row['reason']}")
    if log["not_escapes"]:
        lines.append("Name a task but are not escapes:")
        for row in log["not_escapes"]:
            lines.append(f"  {row['finding_key']} | {row['introduced_by']} | {row['reason']}")
    print_lines(*lines)
    return 0


def handle_finding_reviews(args: argparse.Namespace) -> int:
    """Handle ``foreman finding reviews``: every finding of every review of a task."""

    client = resolve_api_client(args)
    if client is not None:
        reviews = api_call_or_print(
            lambda: client.get(
                f"/projects/{quote_segment(args.project_id)}/findings/reviews/{quote_segment(args.task)}"
            )
        )
        if reviews is None:
            return 1
        if args.as_json:
            print_json(reviews)
            return 0
        print_lines(*_review_lines(reviews))
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        project = resolve_project_or_print(store, args.project_id)
        if project is None:
            return 1
        key = _task_key_or_print(store, args.task, project.id)
        if key is None:
            return 1
        reviews = review_findings_of_task(store, project.id, key)
    if args.as_json:
        print_json(reviews)
        return 0
    print_lines(*_review_lines(reviews))
    return 0


def _collection_of_deleted_task(
    store: ForemanStore, ref: str, project_id: str | None
) -> tuple[str, str] | None:
    """``(project id, task key)`` when ``ref`` is the key of a deleted task whose collection row stays.

    A collection's row outlives its task, so a failed one can still be
    retried. ``None`` when a task has the reference or no row names it;
    ``_SeveralProjects`` when rows in more than one project do (the project is
    then asked for).
    """

    if store.get_task(ref) is not None or store.find_tasks_by_key(ref, project_id=project_id):
        return None
    rows = [row for row in store.review_collections_by_key(ref.strip()) if project_id in (None, row.project_id)]
    if len(rows) > 1:
        raise _SeveralProjects(sorted({row.project_id for row in rows}))
    return (rows[0].project_id, rows[0].task_key) if rows else None


class _SeveralProjects(Exception):
    """The key of a deleted task has collection rows in more than one project."""

    def __init__(self, project_ids: list[str]) -> None:
        super().__init__(project_ids)
        self.project_ids = project_ids


def handle_finding_collect(args: argparse.Namespace) -> int:
    """Handle ``foreman finding collect``: retry collecting a merged task's review findings."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = args.project
        if not project_id:
            task = api_call_or_print(lambda: client.get(f"/tasks/{quote_segment(args.task)}"))
            if task is None:
                return 1
            project_id = task["project_id"]
        payload = api_call_or_print(
            lambda: client.post(
                f"/projects/{quote_segment(project_id)}/findings/collect", {"task": args.task}
            )
        )
        if payload is None:
            return 1
        if args.as_json:
            print_json(payload)
            return 0
        made = payload["findings"]
        if payload.get("task_deleted"):
            print_lines(
                f"{payload['task_key']} was deleted, and its reviews went with it: "
                "nothing was collected, and it is marked collected."
            )
            return 0
        lines = [
            f"Collected {len(made)} finding(s) from {payload['task_key']}'s review "
            f"({payload['reported']} new, {payload['sighted']} seen before)."
        ]
        lines.extend(
            f"  {item['finding_key']} | {item['severity']} | "
            f"{'seen again' if item['sighting'] else 'new'} | {truncate_text(item['title'])}"
            for item in made
        )
        print_lines(*lines)
        return 0

    db_path = resolve_db_path_or_print(args.db)
    if db_path is None:
        return 1
    with ForemanStore(db_path) as store:
        store.initialize()
        try:
            located = _collection_of_deleted_task(store, args.task, args.project)
        except _SeveralProjects as several:
            print(
                f"{args.task} has review findings to collect in several projects "
                f"({', '.join(several.project_ids)}); say which with --project.",
                file=sys.stderr,
            )
            return 1
        if located is None:
            task = resolve_task_or_print(store, args.task, project_id=args.project)
            if task is None:
                return 1
            located = (task.project_id, task.task_key)
        project_id, task_key = located
        project = store.get_project(project_id)
        if project is None:
            print(f"Project not found: {project_id}", file=sys.stderr)
            return 1
        try:
            payload = retry_review_collection(store, project, task_key, cli_mutations(store))
        except (MutationError, ActionFailedError) as exc:
            print(str(exc), file=sys.stderr)
            return 1

    if args.as_json:
        print_json(payload)
        return 0
    made = payload["findings"]
    if payload.get("task_deleted"):
        print_lines(
            f"{payload['task_key']} was deleted, and its reviews went with it: "
            "nothing was collected, and it is marked collected."
        )
        return 0
    lines = [
        f"Collected {len(made)} finding(s) from {payload['task_key']}'s review "
        f"({payload['reported']} new, {payload['sighted']} seen before)."
    ]
    lines.extend(
        f"  {item['finding_key']} | {item['severity']} | "
        f"{'seen again' if item['sighting'] else 'new'} | {truncate_text(item['title'])}"
        for item in made
    )
    print_lines(*lines)
    return 0


def _escape_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--introduced-by",
        metavar="TASK",
        help="The task of this project that let the defect in, by id or key. It is an "
        "escape when that task merged before this was reported.",
    )
    parser.add_argument(
        "--missed-by",
        choices=MISSED_BY,
        help="The earliest check that should have caught it: "
        + "; ".join(f"{name} = {words}" for name, words in MISSED_BY_WORDS.items())
        + ".",
    )
    parser.add_argument(
        "--missing-check", metavar="TEXT", help="The check to add, in one line. An escape's "
        "check becomes a criterion of the task it is accepted into."
    )


def register_finding(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman finding` to the parser."""

    finding_parser = subparsers.add_parser(
        "finding",
        help="What agents, reviews and people found wrong, and a person's decision on each.",
    )
    commands = finding_parser.add_subparsers(
        dest="finding_command", metavar="finding_command", required=True
    )
    project_db_help = f"The database containing the project. {DB_OPTION_NOTE}"
    finding_db_help = f"The database containing the finding. {DB_OPTION_NOTE}"

    def finding_ref(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("finding", help="Finding id or key (FOR-F12).")
        parser.add_argument(
            "--project", help="The project a key belongs to, when several projects have it."
        )

    add = commands.add_parser(
        "add", help="Report a finding. The same report again is a sighting of the first."
    )
    add.add_argument("project_id", help="Project identifier.")
    add.add_argument("--title", required=True, help="What is wrong, in a line.")
    add.add_argument(
        "--severity", required=True, type=str.upper, choices=SEVERITIES, help="S1 (worst) to S4."
    )
    add.add_argument("--detail", help="What is wrong, in full.")
    add.add_argument("--evidence", help="What was run or read, and what it showed.")
    add.add_argument("--path", help="The file it is in; a line number is ignored for matching.")
    add.add_argument("--task", help="The task it was found at, by id or key.")
    add.add_argument("--run", help="The run it was found at.")
    add.add_argument("--commit", help="The commit it was found at.")
    _escape_options(add)
    add_json_option(add)
    add_db_option(add, help_text=project_db_help)
    set_handler(add, handle_finding_add, "finding add")

    listing = commands.add_parser("list", help="List a project's findings, newest first.")
    listing.add_argument("project_id", help="Project identifier.")
    listing.add_argument(
        "--state",
        action="append",
        default=[],
        metavar="STATE",
        help=f"Only these states ({', '.join(FINDING_STATES)}); repeatable or comma-separated.",
    )
    listing.add_argument(
        "--severity",
        action="append",
        default=[],
        metavar="S",
        help="Only these severities (S1 to S4); repeatable or comma-separated.",
    )
    listing.add_argument("--query", "-q", help="Match part of the title, key or path.")
    listing.add_argument("--limit", type=int, default=FINDINGS_PAGE_LIMIT, help="How many to show.")
    listing.add_argument("--offset", type=int, default=0, help="How many to skip.")
    add_json_option(listing)
    add_db_option(listing, help_text=project_db_help)
    set_handler(listing, handle_finding_list, "finding list")

    show = commands.add_parser("show", help="Show a finding, its decision, state and sightings.")
    finding_ref(show)
    add_json_option(show)
    add_db_option(show, help_text=finding_db_help)
    set_handler(show, handle_finding_show, "finding show")

    accept = commands.add_parser(
        "accept",
        help="Accept findings into one new fix task, accepted in the backlog.",
    )
    accept.add_argument("findings", nargs="+", metavar="FINDING", help="Findings, by id or key.")
    accept.add_argument(
        "--project", help="The project the keys belong to, when several projects have them."
    )
    accept.add_argument("--title", help="The new task's title (default: from the findings).")
    accept.add_argument(
        "--label",
        action="append",
        metavar="NAME",
        help="A label the project names for the new task to carry (`unclear` sends it to "
        "the planner). Repeat for several.",
    )
    add_json_option(accept)
    add_db_option(accept, help_text=finding_db_help)
    set_handler(accept, handle_finding_accept, "finding accept")

    decline = commands.add_parser("decline", help="Decline a finding, with the reason.")
    finding_ref(decline)
    decline.add_argument("--reason", required=True, help="Why it is declined.")
    add_json_option(decline)
    add_db_option(decline, help_text=finding_db_help)
    set_handler(decline, handle_finding_decline, "finding decline")

    duplicate = commands.add_parser(
        "duplicate", help="Mark a finding as a repeat of another of its project."
    )
    finding_ref(duplicate)
    duplicate.add_argument("--of", required=True, help="The finding it repeats, by id or key.")
    add_json_option(duplicate)
    add_db_option(duplicate, help_text=finding_db_help)
    set_handler(duplicate, handle_finding_duplicate, "finding duplicate")

    severity = commands.add_parser("severity", help="Correct a finding's severity.")
    finding_ref(severity)
    severity.add_argument("severity", type=str.upper, choices=SEVERITIES, help="S1 to S4.")
    add_json_option(severity)
    add_db_option(severity, help_text=finding_db_help)
    set_handler(severity, handle_finding_severity, "finding severity")

    collect = commands.add_parser(
        "collect",
        help="Retry collecting a merged task's review findings, when it failed or waits. "
        "Never collects them twice.",
    )
    collect.add_argument("task", help="The merged task, by id or key.")
    collect.add_argument(
        "--project", help="The project the key belongs to, when several projects have it."
    )
    add_json_option(collect)
    add_db_option(collect, help_text=f"The database containing the task. {DB_OPTION_NOTE}")
    set_handler(collect, handle_finding_collect, "finding collect")

    escape = commands.add_parser(
        "escape",
        help="Set what let a defect through: the task, what missed it, the check to add. "
        "Shows every finding of that task's reviews.",
    )
    finding_ref(escape)
    _escape_options(escape)
    escape.add_argument(
        "--clear",
        action="append",
        choices=("introduced_by", "missed_by", "missing_check"),
        help="Empty a field. Repeat for several.",
    )
    add_json_option(escape)
    add_db_option(escape, help_text=finding_db_help)
    set_handler(escape, handle_finding_escape, "finding escape")

    check = commands.add_parser(
        "check",
        help="Record an escape's missing check as added: --path and --task (verified against "
        "git), or --note alone (a person's word).",
    )
    finding_ref(check)
    check.add_argument("--path", help="The file the check is in, relative to the repository.")
    check.add_argument(
        "--task", help="The task whose merge added or modified the path, by id or key."
    )
    check.add_argument(
        "--note",
        help="A person's word: what was added and where, for a check outside the repository "
        "(required without --path).",
    )
    check.add_argument(
        "--clear", action="store_true", help="Take the recorded check back; the escape waits again."
    )
    add_json_option(check)
    add_db_option(check, help_text=finding_db_help)
    set_handler(check, handle_finding_check, "finding check")

    escapes = commands.add_parser(
        "escapes", help="List a project's escapes, open first, with what each still waits for."
    )
    escapes.add_argument("project_id", help="Project identifier.")
    add_json_option(escapes)
    add_db_option(escapes, help_text=project_db_help)
    set_handler(escapes, handle_finding_escapes, "finding escapes")

    reviews = commands.add_parser(
        "reviews", help="Show every finding of every review of a task, at every severity."
    )
    reviews.add_argument("project_id", help="Project identifier.")
    reviews.add_argument("task", help="The task, by id or key.")
    add_json_option(reviews)
    add_db_option(reviews, help_text=project_db_help)
    set_handler(reviews, handle_finding_reviews, "finding reviews")

    undo = commands.add_parser(
        "undo", help="Undo the decision on a finding. A task it was accepted into is left alone."
    )
    finding_ref(undo)
    add_json_option(undo)
    add_db_option(undo, help_text=finding_db_help)
    set_handler(undo, handle_finding_undo, "finding undo")
