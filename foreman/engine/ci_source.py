"""Where a project's CI is read, or why it is not (ADR ci-on-the-default-branch).

Read from the project's settings and its repository alone: nothing is asked
of a forge here, so the dashboard and the command line say it from the same
words as the engine that reads.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from ..domain.models import Project
from ..domain.settings import SettingsError, settings_of
from ..forge import ForgeRepository, read_address
from ..repo.git import GitError, run_git
from ..store import ForemanStore

#: The most commits looked through for the merges a pushed commit came with.
_COMMITS_READ = 500


@dataclass(frozen=True, slots=True)
class CiSource:
    """The repository CI is read from, or why it is not read."""

    project: Project
    #: False when the project switched it off.
    on: bool = True
    #: None when CI is not read: ``why_not`` says why.
    repository: ForgeRepository | None = None
    why_not: str = ""
    remote: str = ""
    #: The name of the variable the token is in, or nothing.
    token_env: str = ""

    @property
    def branch(self) -> str:
        return self.project.default_branch

    def pushed(self) -> str | None:
        """The commit the remote has the default branch at, as this repository last saw it, or None."""

        ref = f"refs/remotes/{self.remote}/{self.branch}^{{commit}}"
        return _git(self.project, "rev-parse", "--verify", "--quiet", ref)

    def came_with(self, commit: str, previous: str | None) -> Sequence[str]:
        """The default branch's own commits that were pushed with ``commit``, after ``previous``; itself first."""

        if not previous:
            return [commit]
        found = _git(
            self.project, "rev-list", "--first-parent", f"--max-count={_COMMITS_READ}", f"{previous}..{commit}", "--"
        )
        return (found or "").split() or [commit]


def ci_source(project: Project) -> CiSource:
    """Where the project's CI is read, or why it is not."""

    try:
        settings = settings_of(project)
    except SettingsError:
        return CiSource(project, why_not="the project's settings are not valid")
    if not settings.read_ci:
        return CiSource(project, on=False, why_not="it is switched off for this project")
    remote = settings.merge_push_remote or _remote_of(project)
    if not remote:
        return CiSource(project, why_not="the repository has no remote")
    address = _git(project, "remote", "get-url", remote)
    if not address:
        return CiSource(project, remote=remote, why_not=f"the repository has no remote named {remote}")
    repository = read_address(address)
    if not isinstance(repository, ForgeRepository):
        return CiSource(project, remote=remote, why_not=repository.why)
    return CiSource(project, repository=repository, remote=remote, token_env=settings.ci_token_env)


def keep_tokens_from_children(store: ForemanStore) -> None:
    """Keep every project's token from the code agents write: one engine's environment may hold them all."""

    for project in store.list_projects():
        try:
            settings_of(project)  # notes the name of the token's variable
        except SettingsError:
            continue


def _remote_of(project: Project) -> str:
    """The remote the default branch follows, else ``origin``, else the only one."""

    followed = _git(project, "config", "--get", f"branch.{project.default_branch}.remote")
    if followed and followed != ".":
        return followed
    listed = _git(project, "config", "--get-regexp", r"^remote\..*\.url$") or ""
    names = list(dict.fromkeys(line.split(" ", 1)[0][len("remote.") : -len(".url")] for line in listed.splitlines()))
    if "origin" in names:
        return "origin"
    return names[0] if len(names) == 1 else ""


def _git(project: Project, *args: str) -> str | None:
    """What git prints in the project's repository, or None when it refuses or prints nothing."""

    try:
        result = run_git(project.repo_path, *args, check=False)
    except (GitError, OSError):
        return None
    return result.stdout or None if result.returncode == 0 else None
