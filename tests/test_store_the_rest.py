"""Findings, gates, notifications, tokens, proposals, definitions, the manager's turns and the overview.

These cases hold what the move to Postgres changed in the store's SQL
(docs/guide/moving-the-store-to-postgres.md, task 4), one thing each: lists of keys
and of ``(project, key)`` pairs as JSON, order without ``rowid``, a flag that is
a ``boolean``, the upsert that was ``INSERT OR REPLACE``, a condition on an
optional parameter, case-blind search, and what the store hands outside.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from foreman.domain.findings import Finding, match_key
from foreman.domain.models import (
    Event,
    NotificationDestination,
    Project,
    Proposal,
    Run,
    Sprint,
    Task,
)
from foreman.domain.transitions import Transition, move_task
from foreman.store import DATABASE_ERRORS, INTEGRITY_ERRORS, ForemanStore
from foreman.store.postgres import clean_json_escapes, clean_parameter

NOW = "2026-03-30T10:00:00Z"


def seed(store: ForemanStore, project_id: str = "p1") -> Task:
    store.save_project(Project(
        id=project_id, name=project_id, repo_path=f"/repos/{project_id}",
        workflow_id="development", created_at=NOW, updated_at=NOW,
    ))
    store.save_sprint(Sprint(id=f"s-{project_id}", project_id=project_id, title="S", created_at=NOW))
    return store.save_task(Task(
        id=f"t-{project_id}", sprint_id=f"s-{project_id}", project_id=project_id, title="T",
        status="todo", created_at=NOW,
    ))


def finding(n: int, project_id: str = "p1", **values: object) -> Finding:
    fields: dict[str, object] = dict(
        id=f"f{n}", project_id=project_id, finding_key="", title=f"Title {n}", severity="S3",
        source="person", reported_by="ada", match_key=match_key(None, f"Title {n}"),
        created_at=NOW,
    )
    fields.update(values)
    return Finding(**fields)  # type: ignore[arg-type]


def merge_event(store: ForemanStore, task: Task, n: int, at: str) -> None:
    run = Run(
        id=f"mr{n}", task_id=task.id, project_id=task.project_id, role_id="_builtin:merge",
        workflow_step="merge", agent_backend="builtin", status="completed", created_at=at,
    )
    store.save_run(run)
    store.save_event(Event(
        id=f"me{n}", run_id=run.id, task_id=task.id, project_id=task.project_id,
        event_type="engine.merge", timestamp=at, payload={"sha": f"sha{n}"},
    ))


# --- findings ----------------------------------------------------------------


def test_findings_with_one_time_come_back_in_the_order_they_were_made(store: ForemanStore) -> None:
    seed(store)
    for n in range(1, 13):
        store.save_finding(finding(n))
    keys = [f.finding_key for f in store.list_findings("p1")]
    # F10, F11 and F12 sort before F2 as text: the order is by number, newest first.
    assert [int(key.rsplit("F", 1)[1]) for key in keys] == list(range(12, 0, -1))
    oldest_first = [f.id for f in store.duplicates_of("none")]
    assert oldest_first == []


def test_a_key_is_found_in_any_case(store: ForemanStore) -> None:
    seed(store)
    made = store.save_finding(finding(1))
    assert [f.id for f in store.find_findings_by_key(made.finding_key.lower())] == ["f1"]
    assert [f.id for f in store.find_findings_by_key(made.finding_key.upper(), project_id="p1")] == ["f1"]
    assert store.find_findings_by_key(made.finding_key, project_id="other") == []


def test_findings_are_read_by_lists_of_ids_and_projects(store: ForemanStore) -> None:
    seed(store, "p1")
    seed(store, "p2")
    store.save_finding(finding(1, "p1"))
    store.save_finding(finding(2, "p2", created_at="2026-03-30T11:00:00Z"))
    store.save_finding(finding(3, "p2"))
    assert sorted(store.findings_by_ids(["f1", "f3", "missing"])) == ["f1", "f3"]
    assert [f.id for f in store.list_findings_for_projects(["p2", "p1", "p2"])] == ["f2", "f3", "f1"]
    assert store.list_findings_for_projects([]) == []
    assert store.sighting_counts(["f1", "f2"]) == {}


def test_a_task_is_known_by_its_key_among_pairs_and_its_merges_come_in_the_order_recorded(
    store: ForemanStore,
) -> None:
    task = seed(store)
    key = store.get_task(task.id).task_key
    # The later merge is recorded first: the order is the order recorded, not the clock's.
    merge_event(store, task, 1, "2026-03-30T12:00:00Z")
    merge_event(store, task, 2, "2026-03-30T11:00:00Z")
    facts = store.finding_task_facts([("p1", key), ("p1", "NOPE-1"), None, ("zz", key)])
    assert set(facts) == {("p1", key)}
    assert facts[("p1", key)].status == "todo"
    assert [m.rstrip("Z")[:13] for m in facts[("p1", key)].merges] == [
        "2026-03-30T12", "2026-03-30T11",
    ]
    assert [m.sha for m in store.task_merges("p1", key)] == ["sha1", "sha2"]
    assert store.has_task_merges("p1", key)
    assert store.finding_task_names([("p1", key)])[("p1", key)]["id"] == task.id


def test_findings_accepted_into_a_task_are_read_by_its_key(store: ForemanStore) -> None:
    task = seed(store)
    key = store.get_task(task.id).task_key
    store.save_finding(finding(1, decision="accepted", task_key=key, decided_by="ada", decided_at=NOW))
    store.save_finding(finding(2, found_task_key=key))
    store.save_finding(finding(3))
    assert [f.id for f in store.findings_of_tasks([("p1", key)])[("p1", key)]] == ["f1"]
    assert [f.id for f in store.findings_reported_on_tasks([("p1", key)])[("p1", key)]] == ["f2"]


def test_an_agents_signal_is_found_by_the_digest_in_its_event(store: ForemanStore) -> None:
    task = seed(store)
    made = store.save_finding(finding(1, source="agent", found_task_key="T-1"))
    run = Run(id="r1", task_id=task.id, project_id="p1", role_id="developer",
              workflow_step="develop", agent_backend="claude", status="running", created_at=NOW)
    store.save_run(run)
    store.save_event(Event(
        id="e1", run_id="r1", task_id=task.id, project_id="p1", finding_id=made.id,
        event_type="finding.reported", timestamp=NOW,
        payload={"signal": "digest-1", "source": "agent", "found_task_key": "T-1"},
    ))
    assert store.finding_of_signal("p1", "digest-1").id == "f1"
    assert store.finding_of_signal("p1", "other") is None
    assert store.agent_filings_count("p1", "T-1") == 1
    assert store.agent_filings_count("p1", "T-2") == 0
    store.save_event(Event(
        id="e2", run_id="r1", task_id=task.id, project_id="p1", event_type="signal.rejected",
        timestamp=NOW, payload={"digest": "d2"},
    ))
    assert store.signal_refusal_recorded("p1", task.id, "d2")
    assert not store.signal_refusal_recorded("p1", task.id, "d3")


# --- gates and waivers --------------------------------------------------------


def _waiver(task: Task, n: int, check: str) -> Transition:
    move = move_task(
        task, task.workflow_current_step, made_by="override", outcome="waive", actor="ada",
        reason="r", subject="h",
        passed_over=({"check": check, "branch": "b", "commit": "h", "base": "s"},),
    )
    return replace(move, id=f"w{n}")


def test_a_pass_over_is_found_with_or_without_its_check_and_a_revoked_one_is_not(
    store: ForemanStore,
) -> None:
    task = seed(store)
    store.write_moves_alone([_waiver(task, 1, "no_code_delta"), _waiver(task, 2, "other")])
    task.pending_moves.clear()
    assert [p.transition_id for p in store.pass_overs(task.id)] == ["w2", "w1"]
    assert [p.transition_id for p in store.pass_overs(task.id, "no_code_delta")] == ["w1"]
    assert store.pass_overs(task.id, "none") == []
    assert store.revoke_override(store.get_transition("w2"), revoked_by="ada", revoked_at="2026-03-30T10:00:00Z")
    assert not store.revoke_override(store.get_transition("w2"), revoked_by="ada", revoked_at="2026-03-30T10:00:00Z")
    assert [p.transition_id for p in store.pass_overs(task.id)] == ["w1"]
    # The move itself stays as it was.
    assert store.get_transition("w2").passed_over[0]["check"] == "other"


# --- notifications, tokens, proposals, definitions, the manager ---------------


def test_a_destination_is_a_flag_a_name_is_unique_and_a_delivery_is_queued_once(
    store: ForemanStore,
) -> None:
    seed(store)
    on = NotificationDestination(id="d1", project_id="p1", name="on", target="https://x.example/a")
    off = NotificationDestination(id="d2", project_id="p1", name="off", target="https://x.example/b", enabled=False)
    store.save_notification_destination(on)
    store.save_notification_destination(off)
    assert [d.id for d in store.list_notification_destinations("p1", include_disabled=False)] == ["d1"]
    assert [d.id for d in store.list_notification_destinations("p1")] == ["d1", "d2"]
    assert store.get_notification_destination("d2").enabled is False
    off.enabled = True
    store.save_notification_destination(off)
    assert store.get_notification_destination("d2").enabled is True
    with pytest.raises(INTEGRITY_ERRORS):
        store.save_notification_destination(
            NotificationDestination(id="d3", project_id="p1", name="on", target="https://x.example/c")
        )
    first = store.enqueue_notification_delivery(
        project_id="p1", destination_id="d1", kind="k", payload={"a": 1}, event_id="ev")
    again = store.enqueue_notification_delivery(
        project_id="p1", destination_id="d1", kind="k", payload={"a": 1}, event_id="ev")
    assert first is not None and again is None


def test_two_tokens_never_share_a_hash(store: ForemanStore) -> None:
    seed(store)
    token, secret = store.create_api_token(project_id="p1", name="intake")
    assert store.find_api_token(secret).id == token.id
    assert store.revoke_api_token(token.id).revoked_at
    with pytest.raises(INTEGRITY_ERRORS):
        store._connection.execute(
            "INSERT INTO api_tokens (id, project_id, name, token_hash, scopes_json, created_by, created_at)"
            " VALUES ('dup', 'p1', 'dup', %s, '[]', 'ada', %s)",
            (token.token_hash, NOW),
        )
    store._connection.rollback()


def test_a_proposal_saved_again_replaces_the_one_with_its_id(store: ForemanStore) -> None:
    seed(store)
    proposal = Proposal(id="pr1", project_id="p1", proposed_by="manager", reason="r",
                        operations=[{"kind": "file_task", "title": "T"}])
    store.save_proposal(proposal)
    proposal.state = "confirmed"
    proposal.decided_by = "ada"
    proposal.decided_at = NOW
    proposal.outcome = {"applied": 1}
    store.save_proposal(proposal)
    saved = store.get_proposal("pr1")
    assert (saved.state, saved.decided_by, saved.outcome) == ("confirmed", "ada", {"applied": 1})
    assert saved.operations == [{"kind": "file_task", "title": "T"}]
    assert store.page_proposals("p1")[1] == 1


def test_the_current_revision_of_a_definition_is_the_highest_and_a_removed_one_is_left_out(
    store: ForemanStore,
) -> None:
    seed(store)
    for scope in ("p1", None):
        store.add_definition_revision(project_id=scope, kind="role", definition_id="r", body="v1",
                                      removed=False, changed_by="ada", changed_at=NOW)
        store.add_definition_revision(project_id=scope, kind="role", definition_id="r", body="v2",
                                      removed=False, changed_by="ada", changed_at=NOW)
        assert [d.body for d in store.current_definitions(scope)] == ["v2"]
        store.add_definition_revision(project_id=scope, kind="role", definition_id="r", body="v2",
                                      removed=True, changed_by="ada", changed_at=NOW)
        assert store.current_definitions(scope) == []
        assert [d.revision for d in store.definition_revisions(scope, "role", "r")] == [3, 2, 1]


def test_a_reply_in_progress_is_found_in_the_tool_uses_text(store: ForemanStore) -> None:
    seed(store)
    started = store.start_meta_reply("p1", text="hello")
    assert started is not None
    assert store.meta_reply_in_progress("p1")
    assert store.close_unfinished_meta_replies() == 1
    assert not store.meta_reply_in_progress("p1")
    store.append_meta_turn("p1", role="user", text="go", tool_uses=[{"consumed_event_id": "ev-1"}],
                           origin="supervision")
    assert store.has_consumed_supervision_event("p1", "ev-1")
    assert not store.has_consumed_supervision_event("p1", "ev-2")


# --- the overview -------------------------------------------------------------


def test_the_backlog_is_searched_without_regard_to_case_and_a_percent_is_text(store: ForemanStore) -> None:
    seed(store)
    store.save_sprint(Sprint(id="b1", project_id="p1", title="Backlog", kind="backlog", created_at=NOW))
    for n, title in enumerate(("Fix the Parser", "100% done", "other")):
        store.save_task(Task(id=f"b{n}", sprint_id="b1", project_id="p1", title=title,
                             status="triage", created_at=NOW))
    assert [t.title for t in store.page_backlog_tasks("p1", statuses=["triage"], query="PARSER")[0]] == [
        "Fix the Parser"]
    assert [t.title for t in store.page_backlog_tasks("p1", statuses=["triage"], query="100%")[0]] == [
        "100% done"]
    assert store.page_backlog_tasks("p1", statuses=["triage"], query="_")[1] == 0
    sprints, total = store.page_project_sprints("p1", query="S")
    assert total >= 1 and sprints


def test_milestones_read_a_finished_sprints_checkpoint_from_its_event(store: ForemanStore) -> None:
    seed(store)
    sprint = store.get_sprint("s-p1")
    sprint.status = "completed"
    sprint.started_at = "2026-03-30T09:00:00Z"
    sprint.completed_at = "2026-03-30T10:30:00Z"
    store.save_sprint(sprint)
    store.save_event(Event(
        id="c1", run_id=None, task_id=None, sprint_id="s-p1", project_id="p1",
        event_type="engine.checkpoint", timestamp="2026-03-30T10:31:00Z",
        # The same instant, written in the other form.
        payload={"tag": "checkpoint-1", "sha": "abc", "completed_at": "2026-03-30T10:30:00+00:00"},
    ))
    rows, total = store.page_milestones(project_id="p1")
    finished = [r for r in rows if r.kind == "sprint_finished"]
    assert total == len(rows) and len(finished) == 1
    assert finished[0].checkpoint == {"tag": "checkpoint-1", "sha": "abc", "problem": None}
    assert store.latest_milestones()["p1"].kind == "sprint_finished"


def test_a_finished_sprints_checkpoint_is_the_one_of_its_own_completion(store: ForemanStore) -> None:
    """The newest checkpoint event is not the sprint's when it is of an earlier completion (FOR-F36)."""

    seed(store)
    sprint = store.get_sprint("s-p1")
    sprint.status = "completed"
    sprint.started_at = "2026-03-30T09:00:00Z"
    sprint.completed_at = "2026-03-30T10:30:00Z"
    store.save_sprint(sprint)
    for event_id, at, completed_at, tag in (
        ("c-this", "2026-03-30T10:31:00Z", "2026-03-30T10:30:00+00:00", "checkpoint-this"),
        # Reopened and finished again earlier, but its event was written last.
        ("c-other", "2026-03-30T11:00:00Z", "2026-03-29T10:30:00+00:00", "checkpoint-other"),
    ):
        store.save_event(Event(
            id=event_id, run_id=None, task_id=None, sprint_id="s-p1", project_id="p1",
            event_type="engine.checkpoint", timestamp=at,
            payload={"tag": tag, "sha": "abc", "completed_at": completed_at},
        ))
    (finished,) = [r for r in store.page_milestones(project_id="p1")[0] if r.kind == "sprint_finished"]
    assert finished.checkpoint["tag"] == "checkpoint-this"


def test_a_merge_whose_event_was_pruned_comes_before_the_ones_that_kept_theirs(store: ForemanStore) -> None:
    """Merges are in the order recorded; a pruned one has no number and is the oldest (FOR-F36)."""

    task = seed(store)
    key = store.get_task(task.id).task_key
    merge_event(store, task, 1, "2026-03-30T10:00:00Z")
    merge_event(store, task, 2, "2026-03-30T11:00:00Z")
    merge_event(store, task, 3, "2026-03-30T12:00:00Z")
    with store._connection:
        store._connection.execute("DELETE FROM events WHERE id = %s", ("me2",))
    # Recorded: 2 (event gone), then 1 and 3 by their numbers. NULLS LAST would put 2 last.
    assert [m.sha for m in store.task_merges("p1", key)] == ["sha2", "sha1", "sha3"]
    facts = store.finding_task_facts([("p1", key)])
    assert [m.rstrip("Z")[:13] for m in facts[("p1", key)].merges] == [
        "2026-03-30T11", "2026-03-30T10", "2026-03-30T12",
    ]


# --- what the store hands outside ---------------------------------------------


def test_a_row_with_json_the_database_cannot_hold_is_still_saved(store: ForemanStore) -> None:
    task = seed(store)
    store.save_run(Run(id="r1", task_id=task.id, project_id="p1", role_id="x", workflow_step="m",
                       agent_backend="b", status="completed", created_at=NOW))
    # An emoji cut in two, an escaped NUL and a raw NUL in an agent's output.
    store.save_event(Event(id="e1", run_id="r1", task_id=task.id, project_id="p1",
                           event_type="x", timestamp=NOW, payload={"text": "cut \ud83d here \x00 end"}))
    text = store.get_event("e1").payload["text"]
    assert text.startswith("cut ") and text.endswith(" end")


def test_the_store_says_where_it_is_and_names_the_errors_it_raises(store: ForemanStore) -> None:
    assert store.location.startswith("postgresql://") and "***" not in store.location
    assert store.db_path != store.location and "***" in store.db_path
    with pytest.raises(DATABASE_ERRORS):
        store._connection.execute("SELECT * FROM no_such_table")
    store._connection.rollback()
    with ForemanStore(store.location) as second:
        assert second.schema_version() == store.schema_version()


# --- the cleaning, which needs no database ------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ('{"a": "x\\ud83d"}', '{"a": "x\\ufffd"}'),
        ('{"a": "\\ud83d\\ude00"}', '{"a": "\\ud83d\\ude00"}'),
        ('{"a": "\\ude00 \\ud83d"}', '{"a": "\\ufffd \\ufffd"}'),
        ('{"a": "\\ud83d\\ud83d\\ude00"}', '{"a": "\\ufffd\\ud83d\\ude00"}'),
        ('{"a": "\\u0000x"}', '{"a": "\\ufffdx"}'),
        # An escaped backslash and the letters after it are text, not an escape.
        ('{"a": "\\\\ud83d"}', '{"a": "\\\\ud83d"}'),
        ('{"a": "\\\\\\ud83d"}', '{"a": "\\\\\\ufffd"}'),
    ],
)
def test_json_escapes_the_database_cannot_decode_are_replaced(given: str, expected: str) -> None:
    cleaned = clean_json_escapes(given)
    assert cleaned == expected
    json.loads(cleaned)


def test_only_a_json_document_or_a_nul_is_cleaned() -> None:
    assert clean_parameter("a\x00b") == "a�b"
    assert clean_parameter("a note quoting \\ud83d") == "a note quoting \\ud83d"
    # JSON is cleaned only where the server says a column is JSON (``json=True``).
    assert clean_parameter('["\\ud83d"]') == '["\\ud83d"]'
    assert clean_parameter('["\\ud83d"]', json=True) == '["\\ufffd"]'
    assert clean_parameter(7) == 7
    assert clean_parameter(None) is None
