"""A request that is good for each route of the API that can change something.

``request_for(route, at)`` readies what the request needs in one database (with
requests of its own, or a row) and returns it. Most
routes need nothing: the names of ``RealProject``'s records and an empty body.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from starlette.testclient import TestClient

from copy_support import RealProject, git
from foreman.definitions.question import QUESTION_BLOCKED_REASON
from foreman.definitions.roles import default_roles_dir
from foreman.definitions.workflows import default_workflows_dir
from foreman.domain.api_tokens import INTAKE_SCOPE
from foreman.domain.ci import FAILED, CiJob, moment
from foreman.domain.findings import Finding
from foreman.domain.frozen import Frozen, FrozenPin
from foreman.domain.notes import AUTHOR_RUN, REPORTED, Note
from foreman.domain.models import Event, Run, Sprint, Task
from foreman.engine.document_changes import EVENT_TYPE
from foreman.engine.lock import ENGINE_RESOURCE_TYPE
from foreman.history.records import RunRecords
from foreman.mutations import Mutations
from foreman.mutations.resources import add_resource
from foreman.notifications.delivery import NotificationDispatcher
from foreman.store import ForemanStore
from sign_in_support import TEST_LOGIN, TEST_PASSWORD

NOW = "2026-12-29T10:00:00Z"

#: What a path parameter names when a request says nothing else.
NAMES = {"project_id": "project-1", "sprint_id": "sprint-1", "task_id": "task-underway"}


class At:
    """One database, a dashboard on it, and the real project both databases name."""

    def __init__(self, client: TestClient, address: str, real: RealProject, *, live: bool) -> None:
        self.client = client
        self.address = address
        self.real = real
        self.live = live

    def send(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        """A request that readies another one: it must succeed."""

        answer = self.client.request(method, f"/api/v1{path}", json=body or {})
        assert answer.status_code < 400, f"{method} {path}: {answer.text}"
        return answer.json()

    def save(self, *records: Any) -> None:
        with ForemanStore(self.address) as store:
            for record in records:
                kind = {Task: "task", Sprint: "sprint", Run: "run", Event: "event", Finding: "finding"}[type(record)]
                getattr(store, f"save_{kind}")(record)

    def task(self, status: str = "todo", *, sprint: str = "sprint-1", **fields: Any) -> dict[str, str]:
        self.save(Task(id="task-new", sprint_id=sprint, project_id="project-1", title="New", status=status, **fields))
        return {"task_id": "task-new"}

    def backlog_task(self, *, accept: bool = False) -> dict[str, str]:
        filed = self.send("POST", "/projects/project-1/backlog", {"title": "Filed", "accept": accept})
        return {"task_id": filed["id"]}

    def request(self) -> dict[str, str]:
        """A task an agent filed, for a person to accept or decline."""

        with ForemanStore(self.address) as store:
            backlog = store.ensure_backlog("project-1", created_at=NOW)
        return self.task("triage", sprint=backlog.id, created_by="agent:developer")

    def finding(self) -> dict[str, str]:
        made = self.send("POST", "/projects/project-1/findings", {"title": "Broken", "severity": "S3"})
        return {"finding": made["finding"]["finding_key"]}

    def note(self) -> dict[str, str]:
        """A note an agent wrote: one a person can keep, discard or have fixed."""

        self.save(_run())
        with ForemanStore(self.address) as store:
            note = store.save_note(
                Note(
                    id="note-1", project_id="project-1", note_key="", text="The suite needs a free port.",
                    about_kind="project", author_kind=AUTHOR_RUN, run_id="run-1", role_id="developer",
                    state=REPORTED, created_at=NOW, updated_at=NOW,
                )
            )
        return {"note": note.note_key}

    def person(self) -> dict[str, str]:
        made = self.send("POST", "/people", {"login": "ada", "name": "Ada"})
        return {"person_id": made["person"]["id"], "secret": made["link_path"].rsplit("/", 1)[-1]}

    def member(self) -> dict[str, str]:
        person = self.person()
        self.send("POST", "/projects/project-1/members", {"login": "ada", "role": "member"})
        return person

    def channel(self) -> dict[str, str]:
        return {"channel_id": self.send("POST", "/projects/project-1/notification-channels", CHANNEL)["id"]}

    def proposal(self, *operations: dict[str, Any]) -> dict[str, str]:
        made = self.send(
            "POST", "/projects/project-1/proposals", {"reason": "Because.", "operations": list(operations)}
        )
        return {"proposal_id": made["id"]}

    def running(self) -> None:
        """An agent's step of the task underway, and the engine that runs it. On a copy there is no engine."""

        self.save(_run(status="running", completed_at=None, outcome=None))
        if self.live:
            with ForemanStore(self.address) as store:
                # The lease alone: an ``EngineLock`` renews it, and stops this process once the database is gone.
                assert store.acquire_lease(
                    project_id="project-1", resource_type=ENGINE_RESOURCE_TYPE, resource_id="project-1",
                    holder_id="engine", lease_token="token", duration_seconds=300,
                )

    def at_a_gate(self) -> dict[str, str]:
        return self.task(
            "blocked", blocked_reason="Waiting for merge approval.", workflow_current_step="merge_approval",
            branch_name="fix/task-underway",
        )


CHANNEL = {"name": "chat", "url": "http://127.0.0.1:9/hook"}
QUESTION = {
    "question": "Which store holds it?",
    "options": ["Postgres", "A file"],
    "recommendation": {"option": 1, "why": "It is the source of truth."},
}


def _run(**fields: Any) -> Run:
    return Run(
        **{
            "id": "run-1", "task_id": "task-underway", "project_id": "project-1", "role_id": "developer",
            "workflow_step": "develop", "agent_backend": "claude_code", "status": "completed", "outcome": "done",
            "started_at": NOW, "completed_at": NOW, "created_at": NOW, **fields,
        }
    )


# --- What a request needs ready ---------------------------------------------------------


def _question(at: At):
    task = at.task("blocked", blocked_reason=QUESTION_BLOCKED_REASON, workflow_current_step="develop")
    at.save(_run(task_id="task-new", outcome="ask", record={"kind": "question", "fields": QUESTION}))
    return task, {"option": 1}


def _planned(at: At, *others: str) -> dict[str, str]:
    for name in ("sprint-planned", *others):
        at.save(Sprint(id=name, project_id="project-1", title=name, status="planned", order_index=len(name)))
    return {"sprint_id": "sprint-planned"}


def _resolved(at: At):
    """The active sprint with nothing left to do: it can finish."""

    with ForemanStore(at.address) as store:
        task = store.get_task("task-underway")
        task.status = "cancelled"
        store.save_task(task)
    return {}, {"status": "completed"}


def _sprint_at_its_gate(at: At):
    with ForemanStore(at.address) as store:
        project = store.get_project("project-1")
        settings = {**project.settings, "sprint_workflow": "sprint_checked", "generate_copies": False}
        store.save_project(replace(project, settings=settings))
        store.save_sprint(replace(store.get_sprint("sprint-1"), status="completed"))
        store.save_sprint(Sprint(id="sprint-planned", project_id="project-1", title="Next", status="planned"))
        changes = Mutations(store, via="tests", actor="olga")
        changes.transition_sprint(store.get_sprint("sprint-planned"), "active")
        store._connection.execute(
            "UPDATE workflow_instances SET current_step = 'stuck' WHERE owner_kind = 'sprint' AND owner_id = %s",
            ("sprint-planned",),
        )
        store._connection.commit()
    return {"sprint_id": "sprint-planned"}, {"note": "Look again."}


def _frozen(at: At):
    """The task's branch changed a file a step had frozen."""

    head = git(at.real.repo, "rev-parse", "fix/task-underway")
    with ForemanStore(at.address) as store:
        store.replace_frozen(
            "task-underway",
            expected=store.frozen_record("task-underway"),
            frozen=Frozen(
                files=("task-underway.txt",), commit=git(at.real.repo, "rev-parse", "main"), step="plan",
                pins={"task-underway.txt": FrozenPin("", git(at.real.repo, "rev-parse", "main"), "")},
            ),
        )
    return {}, {"expected_head": head}


def _merged(at: At) -> str:
    """Task-done's merge as recorded, and the commit before it, which it was not merged as."""

    merge = git(at.real.repo, "rev-parse", "main")
    with ForemanStore(at.address) as store:
        task = store.get_task("task-done")
        records = RunRecords(store, NotificationDispatcher(store))
        run = records.create_system_run(task, workflow_step="merge", outcome="success", detail="")
        records.emit_event(
            run, "engine.merge", {"sha": git(at.real.repo, "rev-parse", "main^1"), "target_before": ""}
        )
    return merge


def _escape(at: At) -> dict[str, str]:
    with ForemanStore(at.address) as store:
        key = store.get_task("task-done").task_key
    finding = at.finding()
    at.send(
        "POST", f"/projects/project-1/findings/{finding['finding']}/escape",
        {"introduced_by": key, "missed_by": "review", "missing_check": "a test"},
    )
    return finding


def _checked(at: At):
    finding = _escape(at)
    at.send("POST", f"/projects/project-1/findings/{finding['finding']}/check", {"note": "added by hand"})
    return finding, {}


def _declined(at: At):
    finding = at.finding()
    at.send("POST", f"/projects/project-1/findings/{finding['finding']}/decline", {"reason": "Meant so."})
    return finding, {}


def _token(at: At) -> dict[str, str]:
    made = at.send("POST", "/projects/project-1/tokens", {"name": "ci", "scopes": [INTAKE_SCOPE]})
    return {"token_id": made["id"], "bearer": made["secret"]}


def _chatted(at: At):
    with ForemanStore(at.address) as store:
        store.save_meta_session("project-1", "session-1")
    return {}, None


def _own(kind: str, project: str = ""):
    """A role or workflow of the project's own (or the workspace's), to drop again."""

    def ready(at: At):
        name = _shipped(kind)[0]
        at.send("PUT", f"{project}/{kind}/{name}", _shipped(kind)[1])
        return {"definition_id": name}, None

    return ready


def _saved(kind: str):
    return lambda at: ({"definition_id": _shipped(kind)[0]}, _shipped(kind)[1])


def _shipped(kind: str) -> tuple[str, dict[str, str]]:
    name, folder = {
        "roles": ("developer", default_roles_dir()), "workflows": ("development", default_workflows_dir()),
    }[kind]
    return name, {"text": (folder / f"{name}.toml").read_text(encoding="utf-8")}


def _paused(at: At, what: str):
    at.send("POST", f"{what}/pause", {})
    return {}, {}


def _blocked(at: At, what: str):
    at.send("POST", f"{what}/block", {"reason": "Wait."})
    return {}, {}


def _attention(at: At):
    at.save(
        _run(),
        Event(
            id="event-1", run_id="run-1", task_id="task-underway", project_id="project-1",
            event_type="engine.attention_needed", timestamp=NOW, role_id="orchestrator",
            payload={"trigger": "task_blocked", "task_id": "task-underway"},
        ),
    )
    return {}, {"event_id": "event-1"}


def _running(at: At, body: Any):
    at.running()
    return {}, body


def _documents(at: At):
    at.send("PATCH", "/tasks/task-underway", {"rests_on": ["docs/guide.md"]})
    return {}, {"path": "docs/guide.md"}


def _collected(at: At):
    _merged(at)
    with ForemanStore(at.address) as store:
        return {}, {"task": store.get_task("task-done").task_key}


def _device(at: At, *, approved: bool = False):
    made = at.send("POST", "/auth/device", {"client_name": "laptop"})
    if approved:
        at.send("POST", f"/auth/device/codes/{made['user_code']}/approve")
    return {"user_code": made["user_code"]}, {"device_code": made["device_code"]}


def _gate(at: At) -> dict[str, str]:
    made = at.send("POST", "/projects/project-1/gates", DECISION)
    return {"gate_id": made["id"]}


DECISION = {"sprint_id": "sprint-1", "conflict_description": "Two tasks change one file.", "suggested_order": []}

MANDATE = {"goal": "Ship it.", "sprint_ids": ["sprint-1"], "until": "finished", "daily_limit_usd": 20}


def _ci_failed(at: At):
    with ForemanStore(at.address) as store:
        commit, seen = "c" * 40, moment(NOW)
        store.note_ci_commit("project-1", commit, branch="main", source="github.com/acme/shop", at=seen)
        store.settle_ci_commit("project-1", commit, state=FAILED, jobs=[CiJob("tests", "https://github.com/acme/shop")], at=seen)
    return {}, {"commit": commit, "reason": "Known."}


def _in_charge(at: At, body: Any):
    at.send("POST", "/projects/project-1/mandate", MANDATE)
    return {}, body


#: ``METHOD path`` to what a good request of it is: path parameters beside
#: ``NAMES``, and a body. A route that is not here is sent an empty body.
REQUESTS: dict[str, Callable[[At], tuple[dict[str, str], Any]]] = {
    "POST /projects": lambda at: ({}, {"name": "Another", "repo_path": str(at.real.repo)}),
    "PATCH /projects/{project_id}/settings": lambda at: ({}, {"settings": {"parallel_tasks": 2}}),
    "POST /projects/{project_id}/intake": lambda at: (
        _token(at), {"title": "From CI", "source": {"system": "ci", "external_ref": "1"}},
    ),
    "POST /projects/{project_id}/backlog": lambda at: ({}, {"title": "Filed"}),
    "POST /projects/{project_id}/backlog/plan": lambda at: (
        {}, {"task_ids": [at.backlog_task(accept=True)["task_id"]], "sprint_id": "sprint-1"},
    ),
    "POST /tasks/{task_id}/decline": lambda at: (at.request(), {"reason": "No."}),
    "POST /tasks/{task_id}/unplan": lambda at: (at.task(), {}),
    "POST /projects/{project_id}/ci/aside": _ci_failed,
    "POST /projects/{project_id}/findings": lambda at: ({}, {"title": "Broken", "severity": "S3"}),
    "POST /projects/{project_id}/findings/accept": lambda at: ({}, {"findings": [at.finding()["finding"]]}),
    "POST /projects/{project_id}/findings/collect": _collected,
    "POST /projects/{project_id}/findings/{finding}/decline": lambda at: (at.finding(), {"reason": "Meant so."}),
    "POST /projects/{project_id}/findings/{finding}/escape": lambda at: (
        at.finding(), {"missed_by": "review", "missing_check": "a test"},
    ),
    "POST /projects/{project_id}/findings/{finding}/check": lambda at: (_escape(at), {"note": "added by hand"}),
    "POST /projects/{project_id}/findings/{finding}/check/clear": _checked,
    "POST /projects/{project_id}/findings/{finding}/duplicate": lambda at: (
        at.finding(), {"of": at.send("POST", "/projects/project-1/findings", {"title": "Other", "severity": "S2"})["finding"]["finding_key"]},
    ),
    "POST /projects/{project_id}/findings/{finding}/severity": lambda at: (at.finding(), {"severity": "S1"}),
    "POST /projects/{project_id}/findings/{finding}/undo": _declined,
    "POST /projects/{project_id}/notes": lambda at: ({}, {"text": "The suite needs a free port."}),
    "POST /projects/{project_id}/notes/{note}/keep": lambda at: (at.note(), {}),
    "POST /projects/{project_id}/notes/{note}/discard": lambda at: (at.note(), {"reason": "Not so."}),
    "POST /projects/{project_id}/notes/{note}/fix": lambda at: (at.note(), {"severity": "S3"}),
    "POST /projects/{project_id}/proposals": lambda at: (
        {}, {"reason": "Because.", "operations": [{"kind": "file_task", "title": "Filed"}]},
    ),
    "POST /proposals/{proposal_id}/confirm": lambda at: (
        at.proposal({"kind": "file_task", "title": "Filed"}, {"kind": "cancel_task", "task_id": "task-underway"}), {},
    ),
    "POST /projects/{project_id}/mandate": lambda at: ({}, MANDATE),
    "PATCH /projects/{project_id}/mandate": lambda at: _in_charge(at, {"daily_limit_usd": 30}),
    "POST /projects/{project_id}/mandate/end": lambda at: _in_charge(at, {}),
    "POST /proposals/{proposal_id}/decline": lambda at: (at.proposal({"kind": "file_task", "title": "Filed"}), {}),
    "POST /projects/{project_id}/sprints": lambda at: ({}, {"title": "Next"}),
    "POST /sprints/{sprint_id}/tasks": lambda at: ({}, {"title": "One more"}),
    "POST /sprints/{sprint_id}/move": lambda at: (_planned(at, "sprint-planned-2"), {"direction": "down"}),
    "POST /sprints/{sprint_id}/send-back": _sprint_at_its_gate,
    "DELETE /sprints/{sprint_id}": lambda at: (_planned(at), None),
    "PATCH /sprints/{sprint_id}": _resolved,
    "POST /projects/{project_id}/meta/message": lambda at: ({}, {"message": "What is next?"}),
    "POST /projects/{project_id}/meta/supervise": _attention,
    "POST /projects/{project_id}/gates": lambda at: ({}, DECISION),
    "PATCH /gates/{gate_id}": lambda at: (_gate(at), {"resolution": "accepted"}),
    "POST /projects/{project_id}/engine/commands": lambda at: _running(at, {"command": "shutdown"}),
    "POST /tasks/{task_id}/stop": lambda at: _running(at, {}),
    "POST /sprints/{sprint_id}/stop": lambda at: _running(at, {}),
    "POST /workspace/stop": lambda at: _running(at, {}),
    "POST /tasks/{task_id}/resume": lambda at: _paused(at, "/tasks/task-underway"),
    "POST /sprints/{sprint_id}/resume": lambda at: _paused(at, "/sprints/sprint-1"),
    "POST /sprints/{sprint_id}/block": lambda at: ({}, {"reason": "Wait."}),
    "POST /sprints/{sprint_id}/unblock": lambda at: _blocked(at, "/sprints/sprint-1"),
    "POST /workspace/resume": lambda at: _paused(at, "/workspace"),
    "POST /workspace/block": lambda at: ({}, {"reason": "Wait."}),
    "POST /workspace/unblock": lambda at: _blocked(at, "/workspace"),
    "DELETE /tasks/{task_id}": lambda at: (
        at.task(branch_name="fix/task-underway", worktree_path=at.real.underway.worktree_path), None,
    ),
    "PATCH /tasks/{task_id}": lambda at: ({}, {"title": "Another title"}),
    "POST /tasks/{task_id}/block": lambda at: ({}, {"reason": "Wait."}),
    "POST /tasks/{task_id}/unblock": lambda at: _blocked(at, "/tasks/task-underway"),
    "POST /tasks/{task_id}/order": lambda at: (
        at.save(Task(id="task-next", sprint_id="sprint-1", project_id="project-1", title="Next", order_index=9))
        or at.task(), {"direction": "down"},
    ),
    "POST /tasks/{task_id}/move": lambda at: ({}, {"to_step": "review", "reason": "It is done."}),
    "POST /tasks/{task_id}/block-scope": lambda at: (_blocked(at, "/tasks/task-underway")[0], {"scope": "project"}),
    "POST /tasks/{task_id}/accept-frozen": _frozen,
    "POST /tasks/{task_id}/complete": lambda at: ({}, {"reason": "Done by hand."}),
    "POST /tasks/{task_id}/correct-merge": lambda at: (
        {"task_id": "task-done"}, {"merged": _merged(at), "reason": "The wrong one was recorded."},
    ),
    "POST /tasks/{task_id}/waivers": lambda at: ({}, {"waiver_type": "no_code_delta", "reason": "Meant so."}),
    "POST /tasks/{task_id}/reopen": lambda at: (at.task("cancelled", worktree_path=at.real.done.worktree_path), {}),
    "POST /tasks/{task_id}/accept": lambda at: (at.request(), {}),
    "POST /tasks/{task_id}/approve": lambda at: (at.at_a_gate(), {}),
    "POST /tasks/{task_id}/answer": _question,
    "POST /tasks/{task_id}/deny": lambda at: (at.at_a_gate(), {"note": "Not yet."}),
    "POST /tasks/{task_id}/messages": lambda at: ({}, {"text": "Mind the port."}),
    "PUT /tasks/{task_id}/responsible": lambda at: ({}, {"responsible": None}),
    "POST /tasks/{task_id}/steer": lambda at: _running(at, {"text": "Mind the port."}),
    "POST /tasks/{task_id}/documents/restamp": _documents,
    "POST /projects/{project_id}/tokens": lambda at: ({}, {"name": "ci"}),
    "POST /tokens/{token_id}/revoke": lambda at: ({"token_id": _token(at)["token_id"]}, {}),
    "POST /projects/{project_id}/notification-channels": lambda at: ({}, CHANNEL),
    "POST /notification-channels/{channel_id}/test": lambda at: (at.channel(), {}),
    "DELETE /notification-channels/{channel_id}": lambda at: (at.channel(), None),
    "POST /auth/sign-in": lambda at: ({}, {"login": TEST_LOGIN, "password": TEST_PASSWORD}),
    "POST /auth/password-links/{secret}": lambda at: (at.person(), {"password": "another long password"}),
    "POST /auth/device": lambda at: ({}, {"client_name": "laptop"}),
    "POST /session/tokens": lambda at: ({}, {"name": "script"}),
    "POST /people": lambda at: ({}, {"login": "ada", "name": "Ada"}),
    "POST /people/{person_id}/reset-password": lambda at: (at.person(), {}),
    "POST /people/{person_id}/disable": lambda at: (at.person(), {}),
    "POST /people/{person_id}/enable": lambda at: (at.person(), {}),
    "POST /people/{person_id}/administrator": lambda at: (at.person(), {"is_administrator": True}),
    "POST /projects/{project_id}/members": lambda at: (at.person(), {"login": "ada", "role": "member"}),
    "PATCH /projects/{project_id}/members/{person_id}": lambda at: (at.member(), {"role": "owner"}),
    "DELETE /projects/{project_id}/members/{person_id}": lambda at: (at.member(), None),
    "POST /workers": lambda at: ({}, {"name": "box"}),
    "POST /workers/{worker_name}/revoke": lambda at: (
        at.send("POST", "/workers", {"name": "box"}) and {"worker_name": "box"}, {},
    ),
    "DELETE /projects/{project_id}/meta/session": _chatted,
    "PUT /roles/{definition_id}": _saved("roles"),
    "PUT /workflows/{definition_id}": _saved("workflows"),
    "PUT /projects/{project_id}/roles/{definition_id}": _saved("roles"),
    "PUT /projects/{project_id}/workflows/{definition_id}": _saved("workflows"),
    "DELETE /roles/{definition_id}": _own("roles"),
    "DELETE /workflows/{definition_id}": _own("workflows"),
    "DELETE /projects/{project_id}/roles/{definition_id}": _own("roles", "/projects/project-1"),
    "DELETE /projects/{project_id}/workflows/{definition_id}": _own("workflows", "/projects/project-1"),
    "POST /auth/device/codes/{user_code}/approve": _device,
    "POST /auth/device/codes/{user_code}/deny": _device,
    "POST /auth/device/token": lambda at: _device(at, approved=True),
    "POST /session/tokens/{personal_token_id}/revoke": lambda at: (
        {"personal_token_id": at.send("POST", "/session/tokens", {"name": "script"})["id"]}, {},
    ),
    "POST /waivers/{waiver_id}/revoke": lambda at: (
        {"waiver_id": at.send("POST", "/tasks/task-underway/waivers",
                              {"waiver_type": "no_code_delta", "reason": "Meant so."})["id"]}, {},
    ),
}


def request_for(route: str, at: At) -> dict[str, Any]:
    """A good request of ``route`` (``METHOD /path/{of}/it``), as ``TestClient.request`` takes it."""

    names, body = REQUESTS[route](at) if route in REQUESTS else ({}, {})
    method, path = route.split(" ", 1)
    for name, value in {**NAMES, **names}.items():
        path = path.replace(f"{{{name}}}", value)
    headers = {"Authorization": f"Bearer {names['bearer']}"} if "bearer" in names else {}
    return {"method": method, "url": f"/api/v1{path}", "json": body, "headers": headers}


# --- What only reads ----------------------------------------------------------------------


#: What a GET route is asked with, beside its names.
QUERIES = {
    "/tasks/{task_id}/changes/diff": {"path": "task-underway.txt"},
    "/tasks/{task_id}/documents": {"path": "docs/guide.md"},
    "/tasks/{task_id}/documents/diff": {"path": "docs/guide.md"},
    # Without a limit it fails, on the live database too.
    "/projects/{project_id}/notification-deliveries": {"limit": 50},
}


def ready_to_read(at: At) -> dict[str, str]:
    """Something of each kind a page shows, and the names of it."""

    names = {**at.note(), **at.finding(), **at.proposal({"kind": "file_task", "title": "Filed"}), "run_id": "run-1"}
    at.send("PATCH", "/tasks/task-underway", {"rests_on": ["docs/guide.md"]})
    with ForemanStore(at.address) as store:
        add_resource(store, "phone", project_id="project-1", holders=1, host_level=True)
        add_resource(store, "licence", holders=1, host_level=True)
        task = store.get_task("task-underway")
        # The document it rests on was changed by a merge.
        changed = {
            "path": "docs/guide.md", "named_commit": task.rests_on[0].commit,
            "merge_sha": git(at.real.repo, "rev-parse", "main^1"),
        }
        store.save_event(
            Event(
                id="event-1", run_id="run-1", task_id=task.id, project_id="project-1", event_type=EVENT_TYPE,
                timestamp=NOW, role_id="orchestrator", payload=changed,
            )
        )
    return {**names, "task": task.task_key}


def to_read(route: str, at: At, names: dict[str, str]) -> dict[str, Any]:
    """The request that reads ``route`` (a path), with ``names`` for what is in it."""

    if route.startswith("/auth/password-links/"):
        names = at.person()
    elif route.startswith("/auth/device/"):
        names = _device(at)[0]
    elif route.endswith("/resources/{resource_name}"):
        names = {"resource_name": "phone" if "{project_id}" in route else "licence"}
    path = route
    for name, value in {**NAMES, **names}.items():
        path = path.replace(f"{{{name}}}", value)
    return {"url": f"/api/v1{path}", "params": QUERIES.get(route)}
