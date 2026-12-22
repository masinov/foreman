"""`foreman note`: write, list, show, keep, discard and turn notes into fixes (ADR-0053 decision 7)."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from ..domain.findings import SEVERITIES
from ..domain.notes import ABOUT_KINDS, NOTE_STATES
from ..mutations import MutationError
from ..mutations.authority import NotAllowed
from ..services.actors import show_actors
from ..services.errors import InvalidRequestError, NotFoundError
from ..services.findings import read_finding
from ..services.notes import read_note, read_notes, resolve_about, resolve_note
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
    set_handler,
)
from .remote import ServerRefused, api_call_or_print, print_api_error, quote_segment, resolve_api_client


def _resolve_note_project(client: Any, ref: str, explicit_project: str | None) -> str | None:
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
            client.get(f"/projects/{quote_segment(project_id)}/notes/{quote_segment(ref)}")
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
            f"Note {ref} matches several projects ({', '.join(found)}); say which with --project.",
            file=sys.stderr,
        )
        return None
    print(f"Note not found: {ref}", file=sys.stderr)
    return None


def _split(values: list[str]) -> list[str]:
    return [piece for value in values for piece in (p.strip() for p in value.split(",")) if piece]


def _about_words(note: dict[str, Any]) -> str:
    about = note["about"]
    if about["kind"] == "project":
        return "the project"
    return f"{about['kind']} {about['name'] or about['id']}"


def _summary(note: dict[str, Any]) -> str:
    return (
        f"{note['note_key']} | {note['state_words']} | about {_about_words(note)} | "
        f"{note['written_by']['words']} | {note['text']}"
    )


def _history_line(entry: dict[str, Any]) -> str:
    parts = [entry["at"], entry["kind_words"], f"by {entry['actor']}"]
    detail = entry.get("detail") or {}
    if entry["kind"] == "kept":
        if detail.get("from_answer") and detail.get("task_key"):
            parts.append(f"from answer on {detail['task_key']}")
        elif detail.get("written_kept"):
            parts.append("written kept from the start")
        if detail.get("kept_for_all"):
            parts.append("for all projects")
        elif detail.get("kept_for"):
            parts.append("for " + ", ".join(detail["kept_for"]))
    elif entry["kind"] == "fixed" and detail.get("finding_key"):
        parts.append(f"finding {detail['finding_key']}")
    elif entry["kind"] == "reported_wrong" and detail.get("run_id"):
        parts.append(f"run {detail['run_id']}")
    if entry.get("reason"):
        parts.append(f"reason: {entry['reason']}")
    return " | ".join(parts)


def _detail_lines(note: dict[str, Any]) -> list[str]:
    lines = [
        f"Note: {note['note_key']} ({note['id']}) | project {note['project_id']}",
        note["text"],
        f"About: {_about_words(note)}",
        f"Written by: {note['written_by']['words']}"
        + (f", task {note['written_by']['task_key']}" if note["written_by"]["task_key"] else ""),
        f"Written at: {note['created_at']}",
        f"State: {note['state_words']}"
        + (" (waiting for a person)" if note["waiting_for_a_person"] else ""),
    ]
    if note["finding"] is not None:
        lines.append(
            f"Until this is fixed: {note['finding']['finding_key']} | {note['finding']['title']}"
        )
    if note["ends_at"]:
        lines.append(f"Ends: {note['ends_at']}")
    if note["kept_by"]:
        lines.append(f"Kept by: {note['kept_by']} at {note['kept_at']}")
    if note.get("kept_for_all"):
        lines.append("Kept for: all projects")
    elif note["kept_for"]:
        lines.append(f"Kept for: {', '.join(note['kept_for'])}")
    discarded = note.get("discarded")
    if discarded is not None:
        lines.append(f"Discarded by: {discarded['by']} at {discarded['at']}")
        lines.append(f"Discard reason: {discarded['reason']}")
    ended = note.get("ended")
    if ended is not None:
        when = f" at {ended['at']}" if ended.get("at") else ""
        lines.append(f"Ended: {ended['reason']}{when}")
    wrong = note["reported_wrong"]
    if wrong is not None:
        lines.append(f"Reported wrong by agent:{wrong['role_id']} (run {wrong['run_id']}) at {wrong['at']}")
        lines.append(f"Why: {wrong['reason']}")
    given = note.get("given_to") or {"count": 0, "last": None}
    count = int(given.get("count") or 0)
    last = given.get("last")
    if count and isinstance(last, dict):
        who = str(last.get("task_key") or last.get("owner_id") or "")
        if last.get("project_id") and last.get("project_id") != note["project_id"]:
            who = f"{who} (project {last['project_id']})" if who else f"project {last['project_id']}"
        bits = [
            bit
            for bit in (
                who,
                f"step {last['step']}" if last.get("step") else "",
                f"visit {last['visit']}" if last.get("visit") is not None else "",
                f"run {last['run_id']}" if last.get("run_id") else "",
                f"at {last['at']}" if last.get("at") else "",
            )
            if bit
        ]
        lines.append(f"Given to: {count} step{'s' if count != 1 else ''} (last: {', '.join(bits)})")
    else:
        lines.append("Given to: 0 steps")
    history = note.get("history") or []
    if history:
        lines.append("History:")
        for entry in history:
            lines.append(f"  {_history_line(entry)}")
    return lines


def handle_note_add(args: argparse.Namespace) -> int:
    """Handle ``foreman note add``."""

    client = resolve_api_client(args)
    if client is not None:
        out = api_call_or_print(
            lambda: client.post(
                f"/projects/{quote_segment(args.project_id)}/notes",
                {
                    "text": args.text,
                    "about": args.about,
                    "until": args.until,
                    "kept_for": _split(args.kept_for),
                    "kept_for_all": args.kept_for_all,
                },
            )
        )
        if out is None:
            return 1
        payload = out["note"]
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
                kind, subject = resolve_about(store, project, args.about)
                note = cli_mutations(store).add_note(
                    project,
                    text=args.text,
                    about_kind=kind,
                    about_id=subject,
                    until=args.until,
                    kept_for=_split(args.kept_for),
                    kept_for_all=args.kept_for_all,
                )
            except (InvalidRequestError, NotFoundError, MutationError, NotAllowed) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            payload = show_actors(store, read_note(store, note))
    if args.as_json:
        print_json({"note": payload})
        return 0
    print_lines(f"Wrote {payload['note_key']}, kept from the start.", *_detail_lines(payload))
    return 0


def handle_note_list(args: argparse.Namespace) -> int:
    """Handle ``foreman note list``."""

    client = resolve_api_client(args)
    if client is not None:
        params: dict[str, Any] = {}
        states = _split(args.state)
        about = _split(args.about)
        if states:
            params["state"] = states
        if about:
            params["about"] = about
        if args.to_decide:
            params["to_decide"] = True
        page = api_call_or_print(
            lambda: client.get(f"/projects/{quote_segment(args.project_id)}/notes", params)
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
                page = show_actors(
                    store,
                    read_notes(
                        store,
                        project,
                        states=_split(args.state),
                        about=_split(args.about),
                        to_decide=args.to_decide,
                    ),
                )
            except InvalidRequestError as exc:
                print(str(exc), file=sys.stderr)
                return 1
            project_id, project_name = project.id, project.name
    if args.as_json:
        print_json(page)
        return 0
    lines = [f"Notes: {project_id} | {project_name}"]
    if page["waiting_for_a_person"]:
        lines.append(
            f"Waiting for a person: {page['waiting_for_a_person']} (reported wrong, then reported)."
        )
    if not page["notes"]:
        lines.append("No notes.")
    lines.extend(f"  {_summary(note)}" for note in page["notes"])
    print_lines(*lines)
    return 0


def handle_note_show(args: argparse.Namespace) -> int:
    """Handle ``foreman note show``."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = _resolve_note_project(client, args.note, args.project)
        if project_id is None:
            return 1
        payload = api_call_or_print(
            lambda: client.get(
                f"/projects/{quote_segment(project_id)}/notes/{quote_segment(args.note)}"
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
            try:
                note = resolve_note(store, args.note, project_id=args.project)
            except (NotFoundError, InvalidRequestError) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            payload = show_actors(store, read_note(store, note))
    if args.as_json:
        print_json(payload)
        return 0
    print_lines(*_detail_lines(payload))
    return 0


def handle_note_keep(args: argparse.Namespace) -> int:
    """Handle ``foreman note keep``."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = _resolve_note_project(client, args.note, args.project)
        if project_id is None:
            return 1
        out = api_call_or_print(
            lambda: client.post(
                f"/projects/{quote_segment(project_id)}/notes/{quote_segment(args.note)}/keep",
                {"kept_for": _split(args.kept_for), "kept_for_all": args.kept_for_all},
            )
        )
        if out is None:
            return 1
        payload = out["note"]
    else:
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            try:
                note = resolve_note(store, args.note, project_id=args.project)
                kept = cli_mutations(store).keep_note(
                    note,
                    kept_for=_split(args.kept_for),
                    kept_for_all=args.kept_for_all,
                )
            except (InvalidRequestError, NotFoundError, MutationError, NotAllowed) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            payload = show_actors(store, read_note(store, kept))
    if args.as_json:
        print_json({"note": payload})
        return 0
    print_lines(f"Kept {payload['note_key']}.", *_detail_lines(payload))
    return 0


def handle_note_discard(args: argparse.Namespace) -> int:
    """Handle ``foreman note discard``."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = _resolve_note_project(client, args.note, args.project)
        if project_id is None:
            return 1
        out = api_call_or_print(
            lambda: client.post(
                f"/projects/{quote_segment(project_id)}/notes/{quote_segment(args.note)}/discard",
                {"reason": args.reason},
            )
        )
        if out is None:
            return 1
        payload = out["note"]
    else:
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            try:
                note = resolve_note(store, args.note, project_id=args.project)
                discarded = cli_mutations(store).discard_note(note, args.reason)
            except (InvalidRequestError, NotFoundError, MutationError, NotAllowed) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            payload = show_actors(store, read_note(store, discarded))
    if args.as_json:
        print_json({"note": payload})
        return 0
    print_lines(f"Discarded {payload['note_key']}.", *_detail_lines(payload))
    return 0


def handle_note_fix(args: argparse.Namespace) -> int:
    """Handle ``foreman note fix``."""

    client = resolve_api_client(args)
    if client is not None:
        project_id = _resolve_note_project(client, args.note, args.project)
        if project_id is None:
            return 1
        out = api_call_or_print(
            lambda: client.post(
                f"/projects/{quote_segment(project_id)}/notes/{quote_segment(args.note)}/fix",
                {"severity": args.severity, "title": args.title},
            )
        )
        if out is None:
            return 1
        note_payload = out["note"]
        finding_payload = out["finding"]
        sighting = bool(out.get("sighting"))
    else:
        db_path = resolve_db_path_or_print(args.db)
        if db_path is None:
            return 1
        with ForemanStore(db_path) as store:
            store.initialize()
            try:
                note = resolve_note(store, args.note, project_id=args.project)
                fixed = cli_mutations(store).fix_note(
                    note,
                    severity=args.severity,
                    title=args.title,
                )
            except (InvalidRequestError, NotFoundError, MutationError, NotAllowed) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            note_payload = show_actors(store, read_note(store, fixed.note))
            finding_payload = show_actors(store, read_finding(store, fixed.finding))
            sighting = fixed.sighting
    if args.as_json:
        print_json({"note": note_payload, "finding": finding_payload, "sighting": sighting})
        return 0
    verb = "Tied to existing finding" if sighting else "Filed finding"
    print_lines(
        f"{verb} {finding_payload['finding_key']} ({finding_payload['severity']}) "
        f"from {note_payload['note_key']}.",
        *_detail_lines(note_payload),
    )
    return 0


def register_note(subparsers: argparse._SubParsersAction) -> None:
    """Add `foreman note` to the parser."""

    note_parser = subparsers.add_parser(
        "note",
        help="Notes for whoever works next: short \"when ..., do ...\" texts (ADR-0053 decision 7).",
    )
    commands = note_parser.add_subparsers(dest="note_command", metavar="note_command", required=True)
    project_db_help = f"The database containing the project. {DB_OPTION_NOTE}"
    note_db_help = f"The database containing the note. {DB_OPTION_NOTE}"

    add = commands.add_parser("add", help="Write a note. A person's note is kept from the start.")
    add.add_argument("project_id", help="Project identifier.")
    add.add_argument("--text", required=True, help='The note, short: "When ..., do ...".')
    add.add_argument(
        "--about",
        default="project",
        help="What it is about: project (the default), worker:<name>, resource:<name> or "
        "backend:<name>.",
    )
    add.add_argument("--until", help="The date (2026-12-31) or time it ends.")
    add.add_argument(
        "--for",
        dest="kept_for",
        action="append",
        default=[],
        metavar="PROJECT",
        help="Another project a note about a worker, a resource or a backend is kept for "
        "(or `all` for every project); repeatable or comma-separated.",
    )
    add.add_argument(
        "--all",
        dest="kept_for_all",
        action="store_true",
        help="Keep a note about a worker, a resource or a backend for every project (administrator).",
    )
    add_json_option(add)
    add_db_option(add, help_text=project_db_help)
    set_handler(add, handle_note_add, "note add")

    listing = commands.add_parser(
        "list", help="List a project's notes: those waiting for a person first, then the newest."
    )
    listing.add_argument("project_id", help="Project identifier.")
    listing.add_argument(
        "--to-decide",
        action="store_true",
        help="Only notes waiting for a person: reported notes and notes reported wrong.",
    )
    listing.add_argument(
        "--state",
        action="append",
        default=[],
        metavar="STATE",
        help=f"Only these states ({', '.join(NOTE_STATES)}); repeatable or comma-separated.",
    )
    listing.add_argument(
        "--about",
        action="append",
        default=[],
        metavar="KIND",
        help=f"Only notes about these ({', '.join(ABOUT_KINDS)}); repeatable or comma-separated.",
    )
    add_json_option(listing)
    add_db_option(listing, help_text=project_db_help)
    set_handler(listing, handle_note_list, "note list")

    show = commands.add_parser("show", help="Show a note: what it says, who wrote it, its state and history.")
    show.add_argument("note", help="Note id or key (FOR-N3).")
    show.add_argument("--project", help="The project a key belongs to, when several projects have it.")
    add_json_option(show)
    add_db_option(show, help_text=note_db_help)
    set_handler(show, handle_note_show, "note show")

    keep = commands.add_parser(
        "keep",
        help="Keep a note (reported, reported wrong, or for more projects when shared).",
    )
    keep.add_argument("note", help="Note id or key (FOR-N3).")
    keep.add_argument("--project", help="The project a key belongs to, when several projects have it.")
    keep.add_argument(
        "--for",
        dest="kept_for",
        action="append",
        default=[],
        metavar="PROJECT",
        help="Another project a note about a worker, a resource or a backend is kept for "
        "(or `all` for every project); repeatable or comma-separated.",
    )
    keep.add_argument(
        "--all",
        dest="kept_for_all",
        action="store_true",
        help="Keep a note about a worker, a resource or a backend for every project (administrator).",
    )
    add_json_option(keep)
    add_db_option(keep, help_text=note_db_help)
    set_handler(keep, handle_note_keep, "note keep")

    discard = commands.add_parser("discard", help="Discard a note, with a reason.")
    discard.add_argument("note", help="Note id or key (FOR-N3).")
    discard.add_argument("--reason", required=True, help="Why the note is discarded.")
    discard.add_argument("--project", help="The project a key belongs to, when several projects have it.")
    add_json_option(discard)
    add_db_option(discard, help_text=note_db_help)
    set_handler(discard, handle_note_discard, "note discard")

    fix = commands.add_parser(
        "fix",
        help="File a finding from a note (ADR-0045) and tie the note to it until closed.",
    )
    fix.add_argument("note", help="Note id or key (FOR-N3).")
    fix.add_argument("--project", help="The project a key belongs to, when several projects have it.")
    fix.add_argument(
        "--severity",
        default="S3",
        help=f"Finding severity ({', '.join(SEVERITIES)}; default S3).",
    )
    fix.add_argument("--title", help="Finding title (defaults to the note's text).")
    add_json_option(fix)
    add_db_option(fix, help_text=note_db_help)
    set_handler(fix, handle_note_fix, "note fix")
