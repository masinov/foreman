"""Whether a project's default branch passes its tests, where Foreman knows it.

Foreman tests a task's branch, brought up to date with the default branch, and
then merges it: when the merge's files are the tested ones, the default branch
passed at the merge. A sprint's check tests the default branch itself. The
latest of these is what is known, and it is said of its commit: commits that
came after it are counted, not assumed to pass. What CI said of the branch is
read from the forge and kept apart (``services.ci``).
"""

from __future__ import annotations

from typing import Any

from ..domain.facts import Fact
from ..domain.models import Project
from ..repo.git import GitError, run_git
from .base import Service
from .ci import ci_status

#: How far back to look for a merge whose tests say something of the default branch.
_MERGES_READ = 5


class DefaultBranchService(Service):
    """What the ledger and the repository say of a project's default branch."""

    def get_default_branch(self, project_id: str) -> dict[str, Any]:
        """The branch, its latest known test result, and what CI says of it.

        ``tests`` is ``None`` when none is known; ``ci`` says by itself when
        CI is not read (``services.ci.ci_status``).
        """

        project = self._require_project(project_id)
        return {"branch": project.default_branch, "tests": self._tests(project), "ci": ci_status(self.store, project)}

    def _tests(self, project: Project) -> dict[str, Any] | None:
        checks = self.store.latest_facts(project.id, "tests.result", owner_kind="sprint", limit=1)
        merges = self.store.latest_facts(project.id, "merge.landed", owner_kind="task", limit=_MERGES_READ)
        for fact in sorted([*checks, *merges], key=lambda fact: fact.seq or 0, reverse=True):
            merged = fact.name == "merge.landed"
            result = self._tested_before(project, fact) if merged else fact
            if result is None or result.value.get("uncommitted"):
                continue
            commit = str((fact.value.get("sha") if merged else fact.subject.commit) or "")
            since = _commits_since(project, commit)
            if since is None:
                continue
            task = self.store.get_task(fact.owner_id) if merged else None
            counts = result.value.get("counts") or {}
            return {
                "commit": commit,
                "at": fact.at,
                "passed": result.value.get("exit_code") == 0,
                "counts": {name: counts.get(name) for name in ("tests", "passed", "failed", "skipped")} if counts else None,
                "task_id": task.id if task else None,
                "task_key": task.task_key if task else None,
                "sprint_id": None if merged else fact.owner_id,
                "commits_since": since,
            }
        return None

    def _tested_before(self, project: Project, merge: Fact) -> Fact | None:
        """The test result of what a merge landed: of the branch's head, when the merge has its very files."""

        head, landed = str(merge.value.get("branch_head") or ""), str(merge.value.get("sha") or "")
        results = [
            fact
            for fact in self.store.facts(merge.owner_id, names=("tests.result",))
            if head and fact.subject.commit == head
        ]
        if not results or not landed:
            return None
        trees = _git(project, "rev-parse", f"{head}^{{tree}}", f"{landed}^{{tree}}")
        if trees is None or len(set(trees.split())) != 1:
            return None
        return results[-1]


def _commits_since(project: Project, commit: str) -> int | None:
    """How many commits the default branch has after ``commit``; ``None`` when it is not on it."""

    if not commit or _git(project, "merge-base", "--is-ancestor", commit, project.default_branch) is None:
        return None
    count = _git(project, "rev-list", "--count", f"{commit}..{project.default_branch}")
    return int(count) if count and count.strip().isdigit() else None


def _git(project: Project, *args: str) -> str | None:
    """What git prints in the project's repository, or ``None`` when it refuses."""

    try:
        result = run_git(project.repo_path, *args, check=False)
    except (GitError, OSError):
        return None
    return result.stdout if result.returncode == 0 else None
