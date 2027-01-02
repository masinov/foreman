"""A stand-in for GitHub and a project whose repository's remote is there, for the tests of CI.

The stand-in is a socket on this machine that keeps every byte it is sent.
Nothing here reaches a network: the repository's remote names github.com, and
what the remote has is written into the repository by hand.
"""

from __future__ import annotations

import json
import socket
import subprocess
import tempfile
import threading
import unittest
import unittest.mock
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from foreman.domain.models import Event, NotificationDestination, Project, Run, Sprint, Task
from foreman.engine import ci_source
from foreman.engine.ci_watch import CiWatch
from foreman.forge import GitHub
from foreman.notifications.delivery import NotificationDeliveryWorker
from foreman.store import ForemanStore

START = datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc)
#: What a bad answer does instead of a good one: it is given the open connection.
Misbehaviour = Callable[[socket.socket], None]


class StandInForge:
    """Answers as GitHub's API does, from ``runs`` and ``jobs``, and keeps what it was sent."""

    def __init__(self) -> None:
        self.requests: list[bytes] = []
        self.runs: list[dict[str, Any]] = []
        self.jobs: dict[int, list[dict[str, Any]]] = {}
        #: Sent with every answer.
        self.headers: dict[str, str] = {}
        #: Set to answer every request this way: a status with a body, or something worse.
        self.instead: tuple[int, dict[str, str], bytes] | Misbehaviour | None = None
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._socket.getsockname()[1]}"
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._socket.close()

    # ── what CI did ──────────────────────────────────────────────────────

    def ran(self, commit: str, word: str | None, *, workflow: str = "CI", failed: tuple[str, ...] = (), **fields: Any) -> dict:
        """A run of ``workflow`` for ``commit`` that ended with ``word``, or still runs (None)."""

        number = 1000 + len(self.runs)
        run = {
            "id": number, "name": workflow, "path": f".github/workflows/{workflow}.yml", "workflow_id": sum(map(ord, workflow)),
            "head_branch": "main", "head_sha": commit, "event": "push", "created_at": "2027-01-02T09:00:00Z",
            "status": "completed" if word else "in_progress", "conclusion": word,
            "html_url": "https://elsewhere.example/not-this",
            **fields,
        }
        self.runs.insert(0, run)
        names = [(name, "failure") for name in failed] + [("lint", "success")]
        self.jobs[number] = [
            {"id": number * 10 + index, "name": name, "conclusion": end, "html_url": "https://elsewhere.example/nor-this"}
            for index, (name, end) in enumerate(names)
        ]
        return run

    def paths(self) -> list[str]:
        return [request.split(b" ", 2)[1].decode() for request in self.requests]

    # ── the socket ───────────────────────────────────────────────────────

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(connection,), daemon=True).start()

    def _answer(self, connection: socket.socket) -> None:
        with connection:
            received = b""
            while b"\r\n\r\n" not in received:
                part = connection.recv(65536)
                if not part:
                    return
                received += part
            self.requests.append(received)
            try:
                if callable(self.instead):
                    self.instead(connection)
                    return
                try:
                    status, headers, body = self.instead or (200, {}, json.dumps(self._say(received)).encode())
                except KeyError:  # a run whose jobs the test took away
                    status, headers, body = 500, {}, b"{}"
                head = {"Content-Length": str(len(body)), "Connection": "close", **self.headers, **headers}
                lines = [f"HTTP/1.1 {status} Said", *(f"{name}: {value}" for name, value in head.items())]
                connection.sendall("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
            except OSError:
                return

    def _say(self, request: bytes) -> dict[str, Any]:
        address = urlsplit(request.split(b" ", 2)[1].decode())
        parts, asked = address.path.strip("/").split("/"), parse_qs(address.query)
        if parts[-1] == "jobs":
            jobs = self.jobs[int(parts[-2])]
            return {"total_count": len(jobs), "jobs": jobs}
        runs = self.runs[: int(asked["per_page"][0])]
        return {"total_count": len(self.runs), "workflow_runs": runs}


class Clock:
    def __init__(self) -> None:
        self.at = START

    def __call__(self) -> datetime:
        return self.at

    def pass_(self, **by: float) -> None:
        self.at += timedelta(**by)


class Inbox:
    """Receives a project's notices."""

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.payloads: list[dict[str, Any]] = []

    def send(self, _destination: NotificationDestination, delivery: Any) -> str:
        self.payloads.append(delivery.payload)
        self.texts.append(delivery.payload["text"])
        return "received"


class CiCase(unittest.TestCase):
    """Project ``shop``, its repository at github.com/olga/shop, a stand-in for GitHub, and a clock."""

    remote = "https://github.com/olga/shop.git"

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.forge = StandInForge()
        self.addCleanup(self.forge.close)
        self.clock, self.inbox = Clock(), Inbox()
        self.environ: dict[str, str] = {}
        self.address = self.new_database()
        self.store = ForemanStore(self.address)
        self.addCleanup(self.store.close)
        self.store.initialize()
        self.project = self.a_project("shop", self.remote)
        self.watch = self.a_watch("shop")

    def a_project(self, project_id: str, remote: str | None, **settings: Any) -> Project:
        repo = self.root / project_id
        repo.mkdir()
        self.git(repo, "init", "-q")
        self.git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
        if remote is not None:
            self.git(repo, "remote", "add", "origin", remote)
        project = Project(
            id=project_id, name=project_id.title(), repo_path=str(repo), workflow_id="development",
            default_branch="main", settings=settings,
        )
        self.store.save_project(project)
        self.store.save_sprint(Sprint(id=f"{project_id}-s1", project_id=project_id, title="Sprint 1", status="active"))
        self.store.save_notification_destination(
            NotificationDestination(
                id=f"inbox-{project_id}", project_id=project_id, name="inbox", target="https://inbox.example",
            )
        )
        return project

    def a_watch(self, project_id: str, **options: Any) -> CiWatch:
        return CiWatch(
            self.address, project_id, environ=self.environ, utc_now=self.clock,
            reader=lambda repository, token: GitHub(
                repository, token=token, api=self.forge.url, now=self.clock, silence_seconds=0.3, answer_seconds=0.6
            ),
            deliver=lambda store: NotificationDeliveryWorker(
                store, transport_factory=lambda _destination: self.inbox, utc_now=self.clock
            ),
            **options,
        )

    @staticmethod
    def git(repo: Path | str, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=repo, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def change(self, **settings: Any) -> None:
        project = self.store.get_project("shop")
        project.settings = {**project.settings, **settings}
        self.store.save_project(project)

    def merge(self, title: str | None = None, *, project: str = "shop") -> str:
        """A commit on the default branch; with ``title``, the merge of a task of that title."""

        repo = self.root / project
        self.git(repo, "commit", "-q", "--allow-empty", "-m", title or "By hand")
        commit = self.git(repo, "rev-parse", "HEAD")
        if title is not None:
            self.record_merge(commit, title, project=project)
        return commit

    def record_merge(self, commit: str, title: str, *, project: str = "shop") -> None:
        """What the engine saves once a task's merge has landed as ``commit``."""

        task = self.store.save_task(
            Task(id=f"t-{commit[:8]}", sprint_id=f"{project}-s1", project_id=project, title=title, status="done")
        )
        run = self.store.save_run(
            Run(
                id=f"run-{commit[:12]}", task_id=task.id, project_id=project, role_id="_builtin:merge",
                workflow_step="merge", agent_backend="builtin", status="completed", outcome="success",
            )
        )
        self.store.save_event(
            Event(
                id=f"merge-{commit[:12]}", run_id=run.id, task_id=task.id, project_id=project,
                event_type="engine.merge", timestamp=self.clock().isoformat(), payload={"sha": commit},
            )
        )

    @contextmanager
    def repository_as_it_is(self) -> Iterator[None]:
        """Many looks in a row at a repository that does not change: git is asked each question once."""

        known: dict[tuple[str, ...], str | None] = {}
        ask = ci_source._git

        def remembered(project: Project, *args: str) -> str | None:
            if (project.id, *args) not in known:
                known[(project.id, *args)] = ask(project, *args)
            return known[(project.id, *args)]

        with unittest.mock.patch.object(ci_source, "_git", remembered):
            yield

    def push(self, title: str | None = None, *, project: str = "shop") -> str:
        """``merge``, and the remote has it."""

        commit = self.merge(title, project=project)
        self.git(self.root / project, "update-ref", "refs/remotes/origin/main", commit)
        return commit

    def look(self, watch: CiWatch | None = None, **later: float) -> None:
        """One look of the watch, after some time has passed; what it queued is sent."""

        self.clock.pass_(**later)
        watch = watch or self.watch
        watch.look(self.store)
        watch._send(self.store)

    def key_of(self, commit: str) -> str:
        return self.store.get_task(f"t-{commit[:8]}").task_key

    def state(self, commit: str) -> str:
        return self.store.get_ci_commit("shop", commit).state

    def events(self, event_type: str) -> list[Event]:
        return [event for event in self.store.list_events(project_id="shop") if event.event_type == event_type]

    def every_stored_text(self) -> str:
        """Every row of every table, as text."""

        tables = self.store._connection.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
        ).fetchall()
        return "\n".join(
            str(row["whole"])
            for table in tables
            for row in self.store._connection.execute(
                f"SELECT row_to_json(t)::text AS whole FROM \"{table['table_name']}\" t"
            ).fetchall()
        )
