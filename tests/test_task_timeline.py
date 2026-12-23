"""A task's timeline: its visits, moves and facts, the engine's beside the agent's (FOR-276, ADR-0053).

``foreman task timeline <task> [--json]`` and ``GET /api/v1/tasks/<id>/timeline``
read the ledger (``transitions``, ``facts``) and the task's workflow
instance, and nothing that pruning removes.
"""

from __future__ import annotations

import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from foreman.cli import main
from foreman.cli.tasks.timeline import describe_timeline
from foreman.domain.facts import AGENT_SAID, ENGINE_RAN, ENGINE_SAW, record_fact
from foreman.domain.models import Event, Run, utc_now_text
from foreman.domain.transitions import RouteRecord, move_task
from foreman.domain.timeline import build_timeline
from foreman.mutations import Mutations
from foreman.services import Services
from foreman.store import ForemanStore
from test_task_move import _git, _mias_task, _repo
from test_task_responsible import _as, _client, _team

OLD = "2020-01-01T00:00:00.000000+00:00"


def _given(*parts: tuple[str, str]) -> dict:
    """A ``step.given`` value of ``parts`` (name, digest)."""

    return {
        "digest": "d-" + "-".join(digest for _, digest in parts),
        "size": 10 * len(parts),
        "parts": [
            {"name": name, "place": "section", "digest": digest, "size": 10} for name, digest in parts
        ],
        "files": [],
        "resumes_session": False,
    }


def _run(store: ForemanStore, task, run_id: str, step: str, role: str) -> None:
    """A run of ``step`` started now, with its prompt and one event, finished long ago (so pruning takes it)."""

    now = utc_now_text()
    store.save_run(
        Run(
            id=run_id, task_id=task.id, project_id=task.project_id, role_id=role,
            workflow_step=step, agent_backend="claude_code", status="completed",
            started_at=now, created_at=now, completed_at=OLD,
            prompt_text=None if role.startswith("_builtin:") else f"prompt of {run_id}",
        )
    )
    store.save_event(
        Event(
            id=f"ev-{run_id}", run_id=run_id, task_id=task.id, project_id=task.project_id,
            event_type="workflow.step_completed", timestamp=OLD, payload={"step": step},
        )
    )


def _visit(store: ForemanStore, task_id: str, step: str, run_id: str, role: str, facts) -> object:
    """Start a visit of ``step`` with a run and ``facts`` (name, value, level), and save them."""

    task = store.get_task(task_id)
    task.start_visit(step)
    _run(store, task, run_id, step, role)
    for name, value, level in facts:
        record_fact(task, name, value, level=level, actor=role, step=step, run_id=run_id, subject="c-" + run_id)
    return store.save_task(task)


def _leave(store: ForemanStore, task_id: str, to_step: str | None, outcome: str, run_id: str, **extra) -> None:
    task = store.get_task(task_id)
    move_task(task, to_step, made_by="step", outcome=outcome, run_id=run_id, subject="c-" + run_id, **extra)
    store.save_task(task)


def _story(store: ForemanStore):
    """A task developed, reviewed and denied, developed again, sent past the review by a
    condition to its tests, and blocked there by its owner and unblocked."""

    project, olga, mia, _ = _team(store)
    sprint = _as(store, olga).create_sprint(project, title="First")
    task = store.get_task(_as(store, mia).add_task(sprint, title="Timed").id)
    task.status = "in_progress"
    task.branch_name = "feat/timed"
    move_task(task, "develop", made_by="step", outcome="start", subject="c-0")
    store.save_task(task)

    _visit(store, task.id, "develop", "run-dev-1", "developer", [
        ("step.given", _given(("role", "r1"), ("task", "t1")), ENGINE_RAN),
        ("step.changes", {"from_sha": "c-0", "to_sha": "c-run-dev-1", "files": ["app.py"],
                          "files_total": 1, "added": 3, "removed": 0}, ENGINE_SAW),
        ("report.claims", {"kind": "developer_report", "criteria": [], "not_verified": []}, AGENT_SAID),
    ])
    _leave(store, task.id, "review", "done", "run-dev-1")

    _visit(store, task.id, "review", "run-rev-1", "code_reviewer", [
        ("step.given", _given(("role", "rv"), ("task", "t1")), ENGINE_RAN),
        ("review.verdict", {"outcome": "deny", "decision": "deny", "review_kind": "code"}, AGENT_SAID),
        ("review.tests", [
            {"command": "pytest a", "result": "passed"},
            {"command": "pytest b", "result": "passed"},
            {"command": "pytest c", "result": "passed"},
        ], AGENT_SAID),
        ("review.command", {"command": "pytest a", "cited_as": "tests", "exit_code": 0, "failed": False}, ENGINE_SAW),
        ("review.command", {"command": "pytest b", "cited_as": "tests", "exit_code": 1, "failed": True}, ENGINE_SAW),
    ])
    _leave(store, task.id, "develop", "deny", "run-rev-1")

    _visit(store, task.id, "develop", "run-dev-2", "developer", [
        ("step.given", _given(("role", "r1"), ("task", "t2"), ("feedback", "f1")), ENGINE_RAN),
    ])
    # Only documentation changed: the route on that condition goes to the tests,
    # past the review the default route goes to.
    route = RouteRecord(
        facts={
            "trigger": "completion:done",
            "when": ["changed:docs"],
            "default": False,
            "held": ["changed:docs"],
            "not_held": [],
            "values": {"changed:docs": True},
            "changes": {"head": "c-run-dev-2", "paths": ["docs/a.md"]},
        },
        default_step="review",
    )
    _leave(store, task.id, "test", "done", "run-dev-2", route=route)

    _visit(store, task.id, "test", "run-test-1", "_builtin:run_tests", [
        ("tests.result", {"command": "pytest", "exit_code": 0, "timed_out": False}, ENGINE_RAN),
    ])
    people = Mutations(store, via="cli", actor="olga")
    people.block_task(store.get_task(task.id), "Wait for the release.")
    people.unblock_task(store.get_task(task.id))
    return project, task


def _timeline(store: ForemanStore, task_id: str) -> dict:
    return Services(store).reports.timeline(task_id)


def _visits(timeline: dict) -> list[dict]:
    return [entry for entry in timeline["entries"] if entry["kind"] == "visit"]


def test_each_visit_shows_its_step_what_it_was_given_the_engines_facts_beside_what_was_said_and_its_move(
    store: ForemanStore,
) -> None:
    _, task = _story(store)
    timeline = _timeline(store, task.id)
    visits = _visits(timeline)
    assert [(v["step"], v["visit"]) for v in visits] == [
        ("develop", 1), ("review", 1), ("develop", 2), ("test", 1),
    ]
    develop, review, again, test = visits

    # The step, the run, when, and the commit.
    assert develop["run_id"] == "run-dev-1" and [run["id"] for run in develop["runs"]] == ["run-dev-1"]
    # Each run with what it was given: the whole step.given, nothing left out.
    [run] = develop["runs"]
    assert run["role_id"] == "developer" and run["start_read_from"] == "run"
    assert [given["value"] for given in run["given"]] == [_given(("role", "r1"), ("task", "t1"))]
    assert run["sent"] == [] and run["added"] == []
    assert develop["started_from"] == "c-run-dev-1" and develop["subject"] == "c-run-dev-1"
    assert develop["started_at"] and develop["ended_at"] == develop["move_out"]["at"]
    assert develop["started_at"] <= develop["ended_at"]

    # What it was given, by name, and what differs from the step's previous visit.
    assert [p["name"] for p in develop["given"]["parts"]] == ["role", "task"]
    assert develop["given"]["compared_with_visit"] is None
    assert [(p["name"], p["change"]) for p in again["given"]["parts"]] == [
        ("role", "same"), ("task", "changed"), ("feedback", "added"),
    ]
    assert again["given"]["compared_with_visit"] == 1
    assert again["given"]["compared_with_run"] == "run-dev-1"

    # The engine's facts beside what was said, each with its actor.
    assert [(f["name"], f["level"], f["actor"]) for f in develop["engine"]] == [
        ("step.changes", ENGINE_SAW, "developer"),
    ]
    assert [(f["name"], f["level"]) for f in develop["said"]] == [("report.claims", AGENT_SAID)]
    assert {f["name"] for f in review["engine"]} == {"review.command"}
    assert [f["name"] for f in review["said"]] == ["review.verdict", "review.tests"]
    # The review check's comparison, with the claim.
    checks = {c["command"]: c for c in review["said"][1]["checks"]}
    assert checks["pytest a"]["check"] == "confirmed"
    assert checks["pytest b"]["check"] == "contradicted"
    assert checks["pytest b"]["engine_saw"] == {"exit_code": 1, "failed": True}
    assert checks["pytest c"]["check"] == "not_seen" and checks["pytest c"]["engine_saw"] is None

    # The move out, with who made it.
    assert (develop["move_out"]["to_step"], develop["move_out"]["made_by"]) == ("review", "step")
    assert (review["move_out"]["to_step"], review["move_out"]["outcome"]) == ("develop", "deny")
    assert test["engine"][0]["name"] == "tests.result"
    assert test["move_out"]["made_by"] == "override" and test["move_out"]["outcome"] == "block"
    assert test["move_out"]["actor"] == "olga" and test["move_out"]["reason"] == "Wait for the release."

    # Between visits: the block and its end, with the kind, the scope and who.
    blocks = [entry for entry in timeline["entries"] if entry["kind"] == "block"]
    assert len(blocks) == 1
    block = blocks[0]
    assert (block["block_kind"], block["started"]["actor"], block["started"]["level"]) == (
        "person", "olga", "person_said",
    )
    assert "scope" in block and block["started"]["reason"] == "Wait for the release."
    assert block["ended"]["actor"] == "olga" and block["ended"]["how"] == "unblock"

    # In order: the start, the four visits, the block, the unblock.
    kinds = [(e["kind"], e.get("step") or e.get("outcome")) for e in timeline["entries"]]
    assert kinds[0] == ("move", "start")
    assert kinds[-1] == ("move", "unblock")
    assert kinds.index(("block", None)) > kinds.index(("visit", "test"))


def test_a_step_passed_over_by_a_condition_appears_as_passed_over_with_the_facts_that_decided_it(
    store: ForemanStore,
) -> None:
    _, task = _story(store)
    again = _visits(_timeline(store, task.id))[2]
    move = again["move_out"]
    assert move["to_step"] == "test"
    conditions = move["conditions"]
    assert conditions["default_step"] == "review" and conditions["default_taken"] is False
    assert conditions["passed_over_step"] == {
        "step": "review",
        "why": [{"condition": "changed:docs", "value": True}],
    }
    assert conditions["changes"] == {"head": "c-run-dev-2", "paths": ["docs/a.md"]}
    # A route that is the default passes nothing over.
    assert _visits(_timeline(store, task.id))[0]["move_out"]["conditions"] is None
    # The text names the commit the conditions were read at.
    text = "\n".join(describe_timeline(_timeline(store, task.id)))
    assert "    Read at commit c-run-dev-\n" in text
    assert "    Passed over: review (the default route), because changed:docs = true" in text


def test_the_default_route_taken_passes_no_step_over() -> None:
    from foreman.domain.transitions import Transition

    move = Transition(
        id="tr-1", project_id="p", owner_kind="task", owner_id="t", from_step="develop",
        to_step="review", outcome="done", made_by="step", at=OLD, visit=1, seq=1,
        facts={"trigger": "completion:done", "when": [], "default": True, "held": [],
               "not_held": ["changed:docs"], "values": {"changed:docs": False}},
        default_step="review",
    )
    timeline = build_timeline(
        task={"id": "t", "open_visit": None}, instance=None, transitions=[move], facts=[]
    )
    conditions = timeline["entries"][0]["move_out"]["conditions"]
    assert conditions["passed_over_step"] is None
    assert conditions["not_held"] == [{"condition": "changed:docs", "value": False}]
    # Where the route that did not hold leads is in the pinned workflow; with none, it is not said.
    assert conditions["not_taken"] == []


PINNED = """
[[transitions]]
from = "test"
trigger = "completion:success"
to = "security_review"
when = ["changed:security"]

[[transitions]]
from = "test"
trigger = "completion:success"
to = "plan"
when = ["frozen_touched"]

[[transitions]]
from = "test"
trigger = "completion:success"
to = "review"
"""


def test_a_default_route_names_the_steps_the_pinned_workflow_s_other_routes_lead_to() -> None:
    from foreman.definitions.workflows import text_conditional_routes
    from foreman.domain.transitions import Transition

    def timeline(instance_id: str) -> dict:
        move = Transition(
            id="tr-1", project_id="p", owner_kind="task", owner_id="t", from_step="test",
            to_step="review", outcome="success", made_by="step", at=OLD, visit=1, seq=1,
            facts={"trigger": "completion:success", "when": [], "default": True, "held": [],
                   "not_held": ["changed:security"], "values": {"changed:security": False}},
            default_step="review", instance_id=instance_id,
        )
        return build_timeline(
            task={"id": "t", "task_key": "T-1", "title": "T", "status": "done", "open_visit": None},
            instance={"id": "wi-1", "workflow_id": "w", "digest": "d", "started_at": OLD},
            transitions=[move], facts=[], routes=text_conditional_routes(PINNED),
        )

    # Only the route whose condition the move's record says did not hold.
    shown = timeline("wi-1")
    assert shown["entries"][0]["move_out"]["conditions"]["not_taken"] == [
        {"step": "security_review", "why": [{"condition": "changed:security", "value": False}]}
    ]
    text = "\n".join(describe_timeline({"database": "postgresql://u:p@h/db", **shown}))
    assert "Passed over: security_review, because its route did not hold: changed:security = false" in text
    # A move of another instance is not read with this one's workflow.
    assert timeline("wi-0")["entries"][0]["move_out"]["conditions"]["not_taken"] == []
    assert text_conditional_routes("not toml =") == []


def test_a_run_says_the_program_the_model_and_the_cost_it_is_recorded_with(store: ForemanStore) -> None:
    _, task = _story(store)
    run = store.get_run("run-dev-1")
    run.model, run.cost_usd = "opus", 0.84
    store.save_run(run)
    shown = _visits(_timeline(store, task.id))[0]["runs"][0]
    assert (shown["backend"], shown["model"], shown["cost_usd"]) == ("claude_code", "opus", 0.84)


def test_an_override_appears_with_its_person_its_reason_and_the_checks_passed_over(
    store: ForemanStore, tmp_path: Path, database: str
) -> None:
    repo = _repo(tmp_path, "feat/mias")
    _, _, mia, _, task = _mias_task(store, at="merge_approval", repo=repo)
    task.start_visit("merge_approval")
    task = store.save_task(task)
    _as(store, mia).move_task_to_step(
        task, "merge", reason="Reviewed by hand.", pass_over=["code_review", "no_code_delta"],
        merge_refusals=lambda project, judged: [("no_code_delta", "No file changes."), ("code_review", "No.")],
    )
    head = _git(repo, "rev-parse", "refs/heads/feat/mias")

    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "timeline", task.id, "--json", "--db", database]) == 0
    timeline = json.loads(out.getvalue())
    visit = _visits(timeline)[-1]
    assert (visit["step"], visit["visit"]) == ("merge_approval", 1)
    move = visit["move_out"]
    assert (move["made_by"], move["to_step"], move["outcome"]) == ("override", "merge", "move")
    # The person by login, as every surface shows them.
    assert move["actor"] == "mia"
    assert move["reason"] == "Reviewed by hand."
    assert [check["check"] for check in move["passed_over"]] == ["code_review", "no_code_delta"]
    assert move["passed_over"][0]["commit"] == head
    assert move["revoked"] is False
    assert move["led_to"] == {"step": "merge_approval", "outcome": "deny", "status": "blocked"}

    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "timeline", task.id, "--db", database]) == 0
    text = out.getvalue()
    assert "Move out: merge_approval -> merge on move, by override (mia)" in text
    assert ": Reviewed by hand." in text
    assert f"Check passed over: code_review at {head[:10]}" in text
    assert "Check passed over: no_code_delta" in text

    # --json and the API return the same structure.
    response = _client(database, "olga").get(f"/api/v1/tasks/{task.id}/timeline")
    assert response.status_code == 200, response.text
    assert response.json() == timeline


def test_a_task_whose_runs_and_events_were_pruned_still_has_its_whole_timeline(
    store: ForemanStore, database: str
) -> None:
    project, task = _story(store)
    before = _timeline(store, task.id)
    assert before["runs_not_kept"] == []
    assert _visits(before)[0]["runs"][0]["kept"] == {"run": True, "prompt": True, "events": True}
    # A built-in step never had a prompt: none is missing.
    assert _visits(before)[3]["runs"][0]["kept"] == {"run": True, "prompt": None, "events": True}

    # Prompts stripped, then the runs and every old event pruned.
    task = store.get_task(task.id)
    task.status = "done"
    store.save_task(task)
    stripped = store.strip_old_run_prompts(project_id=project.id, older_than="2021-01-01T00:00:00+00:00")
    assert stripped == 3
    pruned_runs = store.prune_old_runs(project_id=project.id, older_than="2021-01-01T00:00:00+00:00")
    assert pruned_runs == 4
    store.prune_old_events(project_id=project.id, older_than="2999-01-01T00:00:00+00:00")
    assert store.list_runs(task_id=task.id) == [] and store.list_events(task_id=task.id) == []

    after = _timeline(store, task.id)
    # Every visit, every move and every fact is still there.
    # Only when each visit started is read from the ledger now, its runs gone.
    def without_kept(timeline: dict) -> list[dict]:
        return [
            {
                key: value
                for key, value in entry.items()
                if key not in ("runs", "open", "started_at", "start_read_from")
            }
            for entry in timeline["entries"]
        ]

    assert without_kept(after) == without_kept(before)
    assert [(v["step"], v["visit"]) for v in _visits(after)] == [
        ("develop", 1), ("review", 1), ("develop", 2), ("test", 1),
    ]
    # And the detail no longer kept is marked.
    assert after["runs_not_kept"] == sorted(["run-dev-1", "run-rev-1", "run-dev-2", "run-test-1"])
    assert _visits(after)[0]["runs"][0]["kept"] == {"run": False, "prompt": False, "events": False}
    assert _visits(after)[0]["runs"][0]["given"] == _visits(before)[0]["runs"][0]["given"]
    assert {v["start_read_from"] for v in _visits(after)} == {"ledger"}
    # A pruned built-in run had no prompt to lose.
    assert _visits(after)[3]["runs"][0]["kept"] == {"run": False, "prompt": None, "events": False}

    out = StringIO()
    with redirect_stdout(out):
        assert main(["task", "timeline", task.id, "--db", database]) == 0
    text = out.getvalue()
    assert "Pruned: 4 runs no longer kept" in text
    assert "No longer kept: pruned (its record, prompt, transcript and events)" in text
    assert "No longer kept: pruned (its record, transcript and events)" in text
    assert text.count("\ndevelop, visit") == 2


def test_a_run_whose_prompt_alone_was_stripped_is_marked(store: ForemanStore) -> None:
    project, task = _story(store)
    store.strip_old_run_prompts(project_id=project.id, older_than="2021-01-01T00:00:00+00:00")
    kept = _visits(_timeline(store, task.id))[0]["runs"][0]["kept"]
    assert kept == {"run": True, "prompt": False, "events": True}


def test_an_unknown_task_is_refused(store: ForemanStore, database: str) -> None:
    _team(store)
    err = StringIO()
    with redirect_stdout(StringIO()), redirect_stderr(err):
        assert main(["task", "timeline", "FOR-9999", "--db", database]) == 1
    assert "Unknown task" in err.getvalue()
    response = _client(database, "olga").get("/api/v1/tasks/nope/timeline")
    assert response.status_code == 404, response.text
