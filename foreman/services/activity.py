"""What happened in the projects and who did it, for the Activity page and the workspace's Recent."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from ..domain.activity import FEED, MERGE_ROLE, PARTS
from ..domain.actors import person_actor, token_actor
from .base import Service
from .errors import InvalidRequestError

#: How much of a reason a row carries: a line of it is shown, and the rest is on the row's own page.
_DETAIL_READ = 2000

#: What a row carries as the store reads it.
_FIELDS = (
    "source", "id", "kind", "part", "at", "project_id", "project_name", "sprint_id", "sprint_title", "task_id",
    "task_key", "task_title", "finding_key", "finding_title", "step", "role_id", "backend", "model", "status",
    "outcome", "duration_ms", "cost_usd", "actor", "merged_count", "mandate_id", "on_behalf_of",
)


class ActivityService(Service):
    """The activity of one project, or of every project the person sees."""

    def list_activity(
        self,
        *,
        project_id: str | None = None,
        parts: Sequence[str] = (),
        by: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
        count: bool = True,
    ) -> dict[str, Any]:
        """One page, newest first, and how many rows there are (``total``, null without ``count``).

        ``parts`` are of :data:`~foreman.domain.activity.PARTS`; ``by`` is one
        of :meth:`list_actors`; ``query`` is a part of a key or of a title.
        """

        if project_id is not None:
            self._require_project(project_id)
        unknown = sorted(set(parts) - set(PARTS))
        if unknown:
            raise InvalidRequestError(f"part: unknown {', '.join(unknown)}; expected {', '.join(PARTS)}.")
        projects = self._projects_read(project_id)
        rows, total = self.store.page_activity(
            FEED,
            projects=projects,
            parts=parts,
            actors=self._recorded_as(by) if by else (),
            query=(query or "").strip() or None,
            limit=limit,
            offset=offset,
            count=count,
        )
        merges = [row for row in rows if row["role_id"] == MERGE_ROLE and row["outcome"] == "success"]
        landed = self.store.merges_of_runs([row["id"] for row in merges])
        worked = self.store.work_of_tasks([row["task_id"] for row in merges])
        items = []
        for row in rows:
            item = {name: row[name] for name in _FIELDS}
            item["detail"] = row["detail"][:_DETAIL_READ] if row["detail"] else None
            item["checkpoint"] = json.loads(row["checkpoint_json"]) if row["checkpoint_json"] else None
            if row["source"] == "ci":
                item["commit_sha"] = row["subject"]
            if row in merges:
                took, cost = worked.get(row["task_id"], (0, 0.0))
                # The task is whole here: how long its steps took and what they cost.
                # Its detail is what git printed.
                item.update(commit_sha=landed.get(row["id"]), duration_ms=took, cost_usd=cost, detail=None)
            items.append(item)
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    def list_actors(self, project_id: str) -> dict[str, Any]:
        """Everyone who did something in the project (``who``), as ``by`` of :meth:`list_activity` names them."""

        self._require_project(project_id)
        return {"who": self.store.activity_actors(FEED, projects=self._projects_read(project_id))}

    def _projects_read(self, project_id: str | None) -> list[str] | None:
        """The projects to read: the one asked for, those the person sees, or every one (``None``)."""

        if project_id is not None:
            return [project_id]
        if self.person is None or self.person.is_administrator:
            return None
        return [project.id for project in self._visible_projects()]

    def _recorded_as(self, name: str) -> list[str]:
        """How the records write one of ``who``: a person or a token shown by name is recorded by id."""

        written = [name]
        person = self.store.get_person_by_login(name)
        if person is not None:
            written.append(person_actor(person.id))
        if name.startswith("api:"):
            written.extend(token_actor(token.id) for token in self.store.list_api_tokens() if f"api:{token.name}" == name)
        return written
