"""A person puts a failure of CI on the default branch aside (ADR ci-on-the-default-branch).

It is the only change a person makes to what was read from the forge: the
failure stays on record, and it no longer waits for anybody. A pass ends one
by itself.
"""

from __future__ import annotations

from uuid import uuid4

from ..domain.ci import CI_ASIDE_EVENT, CiCommit, outside_text
from ..domain.models import Event, Project
from .base import MutationBase, MutationError

#: The longest reason that is kept.
_REASON_LIMIT = 500


class CiMutations(MutationBase):
    """What a person decides of CI's failures on the default branch."""

    def put_ci_aside(
        self, project: Project, *, commit: str | None = None, reason: str | None = None
    ) -> list[CiCommit]:
        """Put the waiting failures aside, up to ``commit``: the last one the person saw.

        Without ``commit``, every one that waits now. Returns them, the last
        first. One that came after ``commit`` still waits.
        """

        if not self.acting_as_person():  # type: ignore[attr-defined]
            raise MutationError("Only a person may put a failure of CI aside.")
        why = outside_text(reason, limit=_REASON_LIMIT) or None
        with self._one_transaction():
            waiting = self.store.ci_failures_waiting([project.id]).get(project.id, [])
            named = [item for item in waiting if commit is None or item.commit == commit]
            if not named:
                raise MutationError(
                    "No failure of CI waits for a person in this project."
                    if commit is None or not waiting
                    else f"No failure of CI at {commit[:12]} waits for a person: it was ended or put aside already."
                )
            now = self._now()
            aside = self.store.put_ci_aside(project.id, named[0].commit, by=self._acting(), reason=why, at=now)
            self.store.save_event(
                Event(
                    id=f"evt-ci-aside-{uuid4().hex}",
                    run_id=None,
                    task_id=None,
                    project_id=project.id,
                    event_type=CI_ASIDE_EVENT,
                    role_id=self.role,
                    timestamp=now.isoformat(),
                    payload={
                        "by": self._acting(), "via": self.via, "reason": why,
                        "commit": named[0].commit, "commits": [item.commit for item in aside],
                        "branch": named[0].branch,
                    },
                )
            )
        return aside
