"""Per-task git worktrees owned by Foreman.

Every agent step used to run inside the operator's checkout: the engine
checked the task branch out in ``project.repo_path``, the agent edited there,
and the merge step checked the default branch out in the same directory. A
person working in that directory, a second engine, or an interrupted merge
corrupted the run.

This module gives every task its own worktree under a Foreman-owned directory
(``<repo>/.foreman/worktrees/<task-key>/`` by default) plus one shared
*integration* worktree used to land merges on the default branch. The
operator's checkout is never checked out, merged, or restored by the engine
again; it only ever sees refs move.

Ownership rules:

- everything under the worktree root belongs to Foreman. The engine creates,
  reuses, and deletes those directories without asking.
- the operator's checkout belongs to the operator. Foreman reads it (refs,
  ``AGENTS.md``) and writes its context projection into the configured context
  directory, and does nothing else to it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..domain.childenv import AGENT_STEP_ENV
from ..domain.errors import ForemanError
from ..domain.models import Project, Task
from ..domain.on_a_copy import refuse_on_a_copy
from ..domain.settings import ProjectSettings, SettingsError, settings_of, without_database_env
from ..domain.sandbox import SandboxPolicy
from ..store import ForemanStore
#: One lock per repository for what changes its list of worktrees: adding a
#: tree and reclaiming trees. Two tasks of a project run at once in one
#: engine's threads (ADR-0051), and git refuses, or loses, a registration
#: made while another is being written. A tree's setup command runs outside it.
_REPOSITORY_LOCKS: dict[str, threading.Lock] = {}
_REPOSITORY_LOCKS_GUARD = threading.Lock()


def repository_lock(repo_path: str | Path) -> threading.Lock:
    """The lock for changes to one repository's list of worktrees, in this process."""

    key = str(Path(repo_path).resolve())
    with _REPOSITORY_LOCKS_GUARD:
        lock = _REPOSITORY_LOCKS.get(key)
        if lock is None:
            lock = _REPOSITORY_LOCKS[key] = threading.Lock()
        return lock


from .git import (
    GitError,
    branch_exists,
    commits_on_no_branch,
    follow_branch_in_checkout,
    head_sha,
    is_worktree_clean,
    merge_in_progress,
    run_git,
    uncommitted_paths,
    work_not_in_ref,
    worktree_branch,
)

_LOGGER = logging.getLogger(__name__)

#: Directory (relative to the repository root) holding per-task worktrees when
#: the project does not override ``worktree_root``.
DEFAULT_WORKTREE_ROOT = ".foreman/worktrees"

#: Directory name, inside the worktree root, of the shared worktree that the
#: merge built-in uses to land task branches on the default branch.
INTEGRATION_WORKTREE_NAME = "_integration"

#: Name prefix, inside the worktree root, of a sandbox worktree (ADR-0041).
SANDBOX_WORKTREE_PREFIX = "_sandbox-"
#: A file in a sandbox clone's git directory; its presence says Foreman made it.
SANDBOX_CLONE_MARKER = "foreman-sandbox-clone"
#: The name a sandboxed step's own temporary directory starts with.
SANDBOX_TEMP_PREFIX = "foreman-sbx-"
#: What follows the sandbox prefix in the name of a sprint's check tree
#: (``check_tree``): ``_sandbox-sprint-<sprint>``.
SPRINT_CHECK_PREFIX = "sprint-"


def _short_temp_root() -> str:
    """``/tmp`` when it can be used: the engine's ``TMPDIR`` may be long, or shared."""

    root = Path("/tmp")
    return str(root) if root.is_dir() and os.access(root, os.W_OK) else tempfile.gettempdir()

#: Default ceiling on live task worktrees when the project does not set
#: ``max_live_worktrees``. 0 means unlimited.
DEFAULT_MAX_LIVE_WORKTREES = 4

#: Default wall-clock cap for ``worktree_setup_command``.
DEFAULT_SETUP_TIMEOUT_SECONDS = 1800

#: Marker file, written inside a worktree's git admin directory, recording the
#: setup command that last provisioned it. It lives in the admin directory
#: rather than the tree so it never shows up as an untracked file (which would
#: make the tree dirty and block the merge built-in), and so
#: ``git worktree remove`` takes it away with the tree.
SETUP_MARKER_NAME = "foreman-worktree-setup"

#: How much of a failed setup command's output to carry into the error.
_SETUP_OUTPUT_TAIL_CHARS = 2000

_SLUG_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class WorktreeError(ForemanError):
    """Raised when Foreman cannot provide a usable worktree for a task."""


@dataclass(frozen=True, slots=True)
class WorktreeEntry:
    """One worktree registered with git under the Foreman worktree root."""

    path: Path
    branch: str | None
    slug: str
    exists: bool
    is_integration: bool = False
    #: A throwaway working copy of a sandboxed step (see ``sandbox``).
    is_sandbox: bool = False
    # False for a directory under the worktree root that is not a git worktree
    # of this repository. Foreman lists such a directory and never deletes it.
    owned: bool = True
    #: Set on a tree a reclaim kept: what it holds that is on no branch, in
    #: words, and the task it is of (None when no task claims it any more).
    holds: str = ""
    task_id: str | None = None


@dataclass(slots=True)
class Sandbox:
    """One sandboxed step's own clone of the commit under review, and the guard on the task branch.

    The step has a shell and runs as the operator, so what it can reach is
    set by the backend's sandbox (``policy``, see ``runner.sandbox``): it
    writes only in ``path``, has no network and cannot read your home
    directory. The copy is a clone (objects shared with the repository, no
    remote, its own refs and config), not a linked worktree: a linked
    worktree writes the main repository's refs, a clone cannot reach them. A
    commit made in it, a ref moved in it, a config changed in it stay in it.

    ``check`` still compares the task's branch in the repository with the head
    it had when the sandbox opened, puts it back if it moved, and returns why
    the step must fail: the sandbox is the wall, this is the proof it held.
    """

    path: Path
    repo_path: Path
    branch: str
    #: The commit the sandbox is checked out at and the branch head at the start.
    commit: str
    policy: SandboxPolicy = field(default_factory=SandboxPolicy)
    violation: str | None = None

    @property
    def ref(self) -> str:
        return f"refs/heads/{self.branch}"

    def check(self) -> str | None:
        """Return why the step broke the sandbox, or None; a moved branch is restored."""

        current = head_sha(self.repo_path, self.ref)
        if current != self.commit:
            found = f"moved to {current[:12]}" if current else "was deleted"
            restore = run_git(
                self.repo_path, "update-ref", self.ref, self.commit, current or "", check=False
            )
            restored = (
                "Foreman put it back."
                if restore.returncode == 0
                else f"Foreman could not put it back: {restore.stderr or restore.stdout}"
            )
            reason = (
                f"The sandboxed step changed the task's branch: {self.branch} was at "
                f"{self.commit[:12]} when the step began and {found}. A sandboxed step may "
                f"not commit to, move or push the task's branch. {restored}"
            )
            # A later call finds the branch already put back; what the first
            # call found still stands.
            if self.violation is None:
                self.violation = reason
            elif reason not in self.violation:
                self.violation = f"{self.violation} {reason}"
        return self.violation


def worktree_root(project: Project) -> Path:
    """Return the directory holding this project's Foreman-owned worktrees.

    ``worktree_root`` may be absolute (a repository that wants its worktrees on
    another filesystem) or relative to the repository root.
    """

    configured = _settings(project).worktree_root.strip()
    raw_path = Path(configured or DEFAULT_WORKTREE_ROOT).expanduser()
    if raw_path.is_absolute():
        return raw_path
    return Path(project.repo_path) / raw_path


@dataclass(frozen=True, slots=True)
class CheckoutFolders:
    """The folders a path written in one of a project's checkouts may start with.

    Each in two forms, as configured and as resolved, so a symlinked folder
    works whichever form an agent wrote (its ``pwd`` or its ``pwd -P``).
    ``shared`` is True when the worktree root is outside the repository's
    own folder: it may then hold another project's folders too, and only
    this project's checkouts are the repository (``is_project_checkout``).
    """

    repo: tuple[str, ...]
    roots: tuple[str, ...]
    shared: bool


def checkout_folders(project: Project) -> CheckoutFolders:
    """The project's folder and worktree root, as configured and resolved.

    Raises ``WorktreeError`` when the project's settings do not validate.
    Reads nothing on disk but symlinks: a folder that is gone resolves to
    itself.
    """

    repo = Path(project.repo_path)
    root = worktree_root(project)
    repo_forms = tuple(dict.fromkeys((str(repo), str(_resolve(repo)))))
    root_forms = tuple(dict.fromkeys((str(root), str(_resolve(root)))))
    resolved_repo = _resolve(repo)
    shared = not _resolve(root).is_relative_to(resolved_repo)
    return CheckoutFolders(repo=repo_forms, roots=root_forms, shared=shared)


def is_project_checkout(
    project: Project, name: str, *, is_task_slug: Callable[[str], bool]
) -> bool:
    """Whether the folder ``name`` directly under the worktree root is one of the project's checkouts.

    A task's worktree is named after its task (``task_slug``), a review
    sandbox after it too, with ``SANDBOX_WORKTREE_PREFIX``. A folder may be
    gone by the time a report that names it is read, so what is on disk
    decides only where it can: a worktree still there is the project's when
    git links it to this repository. Otherwise the name decides: the slug of
    one of the project's tasks (``is_task_slug``). The integration worktree
    is the project's only when it is there and linked: every project names
    its own the same.
    """

    if not name or name in (".", ".."):
        return False
    sandbox = name.startswith(SANDBOX_WORKTREE_PREFIX)
    folder = worktree_root(project) / name
    try:
        linked_checkout = not sandbox and (folder / ".git").exists()
    except (OSError, ValueError):
        # A name the system cannot check (too long, an embedded NUL) is no
        # checkout of the project's: the path is outside the repository.
        return False
    if linked_checkout:
        manager = WorktreeManager(project)
        try:
            return manager._is_registered(folder) or manager._is_linked_to_this_repository(folder)
        except (GitError, OSError):
            return False
    if name == INTEGRATION_WORKTREE_NAME:
        return False
    slug = name.removeprefix(SANDBOX_WORKTREE_PREFIX) if sandbox else name
    return bool(slug) and is_task_slug(slug)


def task_slug(task: Task) -> str:
    """Return the directory name for one task's worktree.

    The Jira-style task key is used when the task has one because it is what an
    operator sees in `foreman task list`; the opaque id is the fallback.
    """

    candidate = (task.task_key or "").strip() or task.id
    slug = _SLUG_SAFE.sub("-", candidate).strip("-.")
    if not slug or slug == INTEGRATION_WORKTREE_NAME:
        slug = _SLUG_SAFE.sub("-", task.id).strip("-.")
    if not slug:
        raise WorktreeError(f"Task {task.id!r} has no usable worktree name.")
    return slug


class WorktreeManager:
    """Create, reuse, and remove the worktrees owned by one project."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.repo_path = Path(project.repo_path)
        self.root = worktree_root(project)

    # ── Preflight ───────────────────────────────────────────────────────────

    def is_git_repository(self) -> bool:
        """Return whether ``repo_path`` is a git repository at all."""

        if not self.repo_path.is_dir():
            return False
        result = run_git(self.repo_path, "rev-parse", "--git-dir", check=False)
        return result.returncode == 0

    def preflight(self) -> None:
        """Fail fast when this repository cannot host Foreman worktrees.

        Called once at run start so a project whose git is too old, or whose
        worktree root would be committed, stops with an explanation instead of
        failing halfway through a task.
        """

        if not self.is_git_repository():
            return

        support = run_git(self.repo_path, "worktree", "list", "--porcelain", check=False)
        if support.returncode != 0:
            detail = support.stderr or support.stdout or "git worktree is unavailable"
            raise WorktreeError(
                f"This git installation does not support worktrees, which Foreman "
                f"needs to run a task without touching {self.repo_path}. Upgrade git "
                f"to 2.5 or newer. Detail: {detail}"
            )

        self._assert_root_is_ignored()

    def _assert_root_is_ignored(self) -> None:
        """Refuse to place worktrees somewhere git would try to commit them."""

        try:
            relative = self.root.resolve().relative_to(self.repo_path.resolve())
        except (ValueError, OSError):
            # Root lives outside the repository: nothing for git to track.
            return
        if not str(relative) or str(relative) == ".":
            raise WorktreeError(
                "worktree_root must not be the repository root itself."
            )
        probe = f"{relative.as_posix()}/{INTEGRATION_WORKTREE_NAME}"
        result = run_git(self.repo_path, "check-ignore", "-q", probe, check=False)
        if result.returncode != 0:
            raise WorktreeError(
                f"Foreman worktrees would live in {relative.as_posix()!r}, which git "
                f"does not ignore in {self.repo_path}. Add it to .gitignore (the "
                f"scaffolded default is `.foreman/`) or point the `worktree_root` "
                f"setting somewhere ignored, then run again."
            )

    # ── Layout ──────────────────────────────────────────────────────────────

    def path_for(self, task: Task) -> Path:
        """Return where this task's worktree lives, whether or not it exists."""

        return self.root / task_slug(task)

    @property
    def integration_path(self) -> Path:
        """Return the shared worktree used to land merges on the default branch."""

        return self.root / INTEGRATION_WORKTREE_NAME

    # ── Lifecycle ───────────────────────────────────────────────────────────

    def ensure(self, task: Task) -> Path:
        """Return the task's worktree, creating it when it does not exist yet.

        The task branch is created from the default branch when it is missing,
        which is what happens on a task's first develop visit. An existing
        worktree is reused as it is, so work paused at a gate, a quota reset,
        or a review round comes back to the same tree.
        """

        branch = (task.branch_name or "").strip()
        if not branch:
            raise WorktreeError(
                f"Task {task.id!r} has no branch name; a worktree needs one."
            )
        path = self.path_for(task)
        return self._ensure_at(path, branch)

    def ensure_integration(self) -> Path:
        """Return the worktree checked out at the default branch for merges.

        Not provisioned with ``worktree_setup_command``: only ``_builtin:merge``
        works here, and it runs git and nothing else. Building an environment
        this tree would never use would cost a full one per project.

        A merge left half-done here is aborted first. Only the engine merges in
        this tree, and it concludes or aborts every merge it starts, so an
        unconcluded one is what a killed engine left behind; without this the
        tree would refuse every later merge until an operator found it.

        The tree is then brought to the default branch's head. A commit made to
        that branch from another checkout (a person's hand commit) moves the
        ref under this tree but not its files, which then read as a staged
        change and block every merge (FOR-F7). When the index is exactly a
        commit of the branch's history, the files are moved on the way a
        fast-forward pull would (``follow_branch_in_checkout``, ADR-0031);
        anything staged that was never committed is left for the merge's
        preflight to report.
        """

        path = self.integration_path
        if self._is_live_worktree(path) and merge_in_progress(path):
            result = run_git(path, "merge", "--abort", check=False)
            if result.returncode != 0:
                raise WorktreeError(
                    f"The integration worktree {path} holds an interrupted merge that "
                    f"could not be aborted: {result.stderr or result.stdout}"
                )
        branch = self.project.default_branch
        self._ensure_at(path, branch, setup=False)
        head = head_sha(path, f"refs/heads/{branch}")
        if head is not None:
            followed = follow_branch_in_checkout(path, branch, head)
            if followed.state == "left":
                # The merge's preflight reports the tree; this says why it was not moved.
                _LOGGER.warning(
                    "The integration worktree %s was left behind %s: %s", path, branch, followed.reason
                )
        return path

    def _ensure_at(self, path: Path, branch: str, *, setup: bool = True) -> Path:
        if self._is_live_worktree(path):
            if worktree_branch(path) != branch:
                self._checkout(path, branch)
            # A tree created before the setting existed, or one whose setup was
            # interrupted, is provisioned on this visit rather than silently
            # running steps in an environment that was never built.
            if setup:
                self._run_setup_command(path)
            return path

        with repository_lock(self.repo_path):
            self._add_tree(path, branch)
        if setup:
            self._run_setup_command(path)
        return path

    def _add_tree(self, path: Path, branch: str) -> None:
        """Register the tree at ``path`` on ``branch``, under the repository's lock."""

        refuse_on_a_copy()
        # A registered worktree whose directory an operator deleted, or a
        # leftover empty directory, must not block the new one.
        self.prune_registrations()
        if self.is_half_removed(path) and any(path.iterdir()):
            # What an interrupted removal left of this task's own tree.
            self._clear_for_new_tree(path, branch)
        if path.exists():
            if any(path.iterdir()):
                raise WorktreeError(
                    f"{path} exists but is not a git worktree. Remove it and run again."
                )
            path.rmdir()

        path.parent.mkdir(parents=True, exist_ok=True)
        # ``--force`` because the worktree root belongs to Foreman: whether the
        # operator happens to have this branch checked out in their own tree is
        # not allowed to decide whether a task can run.
        if branch_exists(self.repo_path, branch):
            args = ("worktree", "add", "--force", str(path), branch)
        else:
            args = (
                "worktree",
                "add",
                "--force",
                "-b",
                branch,
                str(path),
                self.project.default_branch,
            )
        try:
            run_git(self.repo_path, *args)
        except GitError as exc:
            raise WorktreeError(f"Could not create worktree at {path}: {exc}") from exc
        self._link_shared_paths(path)

    def _clear_for_new_tree(self, path: Path, branch: str) -> None:
        """Clear the half-removed tree at ``path``, or say which files keep it there."""

        if not branch_exists(self.repo_path, branch):
            return
        try:
            left = self.clear_half_removed(path, branch)
        except (GitError, OSError) as exc:
            raise WorktreeError(
                f"{path} is half removed, and Foreman could not tell whether it holds "
                f"work that is not on {branch!r}: {exc}"
            ) from exc
        if left:
            raise WorktreeError(
                f"{path} exists but is not a git worktree (its .git file, or the folder that "
                f"file names, is gone), and it "
                f"holds files that are not on {branch!r}: {_named(left)}. Move what you want to "
                "keep, remove the folder and run again."
            )

    @contextmanager
    def sandbox(self, task: Task) -> Iterator[Sandbox]:
        """Open a clone of the task's branch head for one step.

        A clone of the repository (objects shared, no remote), detached at the
        commit under review, linked and set up as a task worktree is
        (``worktree_link_paths``, ``worktree_setup_command``, run afresh
        because the tree is new), and removed on the way out whether the step
        succeeded, failed, was killed, or never started because setup failed.
        A copy an earlier engine left behind under the same name is replaced.
        """

        branch = (task.branch_name or "").strip()
        commit = head_sha(self.repo_path, f"refs/heads/{branch}") if branch else None
        if not commit:
            raise WorktreeError(
                f"Task {task.id!r} has no branch with a commit to review, so there is "
                "nothing to open a sandbox on."
            )
        path = self.root / f"{SANDBOX_WORKTREE_PREFIX}{task_slug(task)}"
        self._replace_leftover(path)
        box: Sandbox | None = None
        temp_dir: Path | None = None
        try:
            self._clone_without_remote(path, commit)
            self._link_shared_paths(path)
            temp_dir = Path(tempfile.mkdtemp(prefix=SANDBOX_TEMP_PREFIX, dir=_short_temp_root()))
            box = Sandbox(
                path=path,
                repo_path=self.repo_path,
                branch=branch,
                commit=commit,
                policy=replace(self._sandbox_policy(path), temp_dir=temp_dir),
            )
            self._run_setup_command(path)
            yield box
        finally:
            try:
                # Anything the step did to the branch is undone even when the
                # step was killed and nobody reads the verdict.
                if box is not None:
                    box.check()
            finally:
                self._remove_clone(path)
                if temp_dir is not None:
                    shutil.rmtree(temp_dir, ignore_errors=True)

    @contextmanager
    def check_tree(self, sprint_id: str) -> Iterator[tuple[Path, str]]:
        """Open a tree of its own at the default branch's head, for a check of a sprint (ADR-0053 decision 1).

        Yields the tree and the commit it is at. Provisioned as a review's
        tree is (``sandbox``): a clone of the repository with no remote,
        detached at the commit, linked (``worktree_link_paths``) and set up
        (``worktree_setup_command``), and removed on the way out however the
        check ended. It is never the tree the engine merges in
        (``ensure_integration``): a check does not see a merge half-made, and
        what it leaves behind does not reach the next merge. A tree an
        earlier engine left under the same name is replaced.
        """

        branch = self.project.default_branch
        commit = head_sha(self.repo_path, f"refs/heads/{branch}")
        if not commit:
            raise WorktreeError(
                f"The default branch {branch!r} has no commit, so there is nothing to check."
            )
        slug = _SLUG_SAFE.sub("-", sprint_id).strip("-.") or "sprint"
        path = self.root / f"{SANDBOX_WORKTREE_PREFIX}{SPRINT_CHECK_PREFIX}{slug}"
        self._replace_leftover(path)
        try:
            self._clone_without_remote(path, commit)
            self._link_shared_paths(path)
            self._run_setup_command(path)
            yield path, commit
        finally:
            self._remove_clone(path)

    def _replace_leftover(self, path: Path) -> None:
        """Remove a clone an earlier engine left at ``path``; refuse a folder Foreman did not make."""

        refuse_on_a_copy()
        if path.exists() or self._is_registered(path):
            self._remove_clone(path)
            if path.exists():
                raise WorktreeError(f"{path} exists and is not a Foreman sandbox. Remove it.")
        path.parent.mkdir(parents=True, exist_ok=True)

    def _clone_without_remote(self, path: Path, commit: str) -> None:
        """Make ``path`` a clone of the repository at ``commit``, with no remote."""

        refuse_on_a_copy()
        try:
            run_git(
                self.repo_path, "clone", "--shared", "--no-checkout", "--quiet",
                str(self.repo_path), str(path),
            )
            # Marked before anything else can fail, so a clone left by an
            # engine killed here is still known for Foreman's own.
            (path / ".git" / SANDBOX_CLONE_MARKER).write_text("sandbox\n", encoding="utf-8")
            run_git(path, "remote", "remove", "origin")
            # The operator's identity, as the repository resolves it: the
            # sandbox cannot read ~/.gitconfig, and a project's tests that
            # commit need one (git refuses to commit without).
            for key in ("user.name", "user.email"):
                value = run_git(self.repo_path, "config", key, check=False).stdout.strip()
                if value:
                    run_git(path, "config", key, value)
            run_git(path, "checkout", "--quiet", "--detach", commit)
        except GitError as exc:
            self._remove_clone(path)
            raise WorktreeError(f"Could not create sandbox at {path}: {exc}") from exc

    def _remove_clone(self, path: Path) -> None:
        refuse_on_a_copy()
        if not self._is_inside_root(path):
            raise WorktreeError(
                f"Refusing to remove {path}: it is outside the Foreman worktree root "
                f"{self.root}."
            )
        if path.exists() and self._is_sandbox_clone(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            self.remove_path(path)

    def _is_sandbox_clone(self, path: Path) -> bool:
        """A clone Foreman made for a sandbox: named as one, in the root, with its own ``.git``.

        Not the marker alone: it is in the clone, and the step in it can
        delete it; a clone without it would then wedge every later review of
        the task ("exists and is not a Foreman sandbox").
        """

        if (path / ".git" / SANDBOX_CLONE_MARKER).is_file():
            return True
        return (
            path.name.startswith(SANDBOX_WORKTREE_PREFIX)
            and self._is_inside_root(path)
            and (path / ".git").is_dir()
            and not (path / ".git").is_symlink()
        )

    def _sandbox_policy(self, path: Path) -> SandboxPolicy:
        """What a step in the sandbox at ``path`` may read, write and reach.

        Reads of the operator's home directory and of the directory the
        repository sits in (other projects) are closed, except the sandbox
        itself, the repository's objects (the clone shares them), what
        ``worktree_link_paths`` links in, and the project's own
        ``sandbox_read_paths``. Hosts: the project's ``sandbox_allowed_hosts``.
        """

        settings = _settings(self.project)
        repo = _resolve(self.repo_path)
        readable = [_resolve(path), repo / ".git" / "objects"]
        for name in _link_paths(self.project):
            target = path / name
            if target.is_symlink():
                readable.append(_resolve(target))
        readable.extend(
            _resolve(Path(entry).expanduser()) for entry in settings.sandbox_read_paths
        )
        roots = [_resolve(Path.home())]
        if repo.parent != repo.parent.parent:
            roots.append(repo.parent)
        return SandboxPolicy(
            allowed_hosts=settings.sandbox_allowed_hosts,
            deny_roots=tuple(dict.fromkeys(roots)),
            read_paths=tuple(dict.fromkeys(readable)),
            allow_unix_sockets=settings.sandbox_allow_unix_sockets,
        )

    def remove_stale_sandboxes(self) -> tuple[Path, ...]:
        """Remove every sandbox; call it only when no step can be running one.

        A sandbox is removed when its step ends, however it ends, unless the
        engine was killed hard. The engine holds the project's lock, so at its
        start no step of this project is running, and what is left is a
        leftover of the engine that died.
        """

        self.prune_registrations()
        removed: list[Path] = []
        for entry in self.list():
            if entry.is_sandbox and entry.owned:
                self._remove_clone(entry.path)
                if not entry.path.exists():
                    removed.append(entry.path)
        return tuple(removed)

    def remove(self, task: Task) -> bool:
        """Remove one task's worktree. Returns whether anything was removed."""

        return self.remove_path(self.path_for(task))

    def remove_path(self, path: Path) -> bool:
        """Remove one Foreman-owned worktree directory and its registration."""

        refuse_on_a_copy()
        if not self._is_inside_root(path):
            raise WorktreeError(
                f"Refusing to remove {path}: it is outside the Foreman worktree root "
                f"{self.root}."
            )
        if _resolve(path) == _resolve(self.root):
            raise WorktreeError(f"Refusing to remove the worktree root {self.root} itself.")
        if path.exists() and not self.is_owned(path):
            # The root is a setting, so it can point at a directory holding
            # other things. Only a git worktree of this repository is ours.
            return False
        removed = False
        if path.exists() or self._is_registered(path):
            result = run_git(
                self.repo_path, "worktree", "remove", "--force", str(path), check=False
            )
            removed = result.returncode == 0
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            removed = True
        self.prune_registrations()
        return removed

    def work_held(self, path: Path, branch: str) -> str:
        """What would be lost with the tree at ``path``, in words; empty when nothing would.

        Uncommitted files, and commits its HEAD holds that are on no branch.
        A half-removed tree has no HEAD to ask: its files are compared with
        ``branch``, its task's. Raises ``GitError`` when git cannot say,
        ``WorktreeError`` when there is no branch to compare with.
        """

        if self.is_half_removed(path):
            if not branch or not branch_exists(self.repo_path, branch):
                raise WorktreeError(f"{path} is half removed and has no branch to compare it with.")
            left = work_not_in_ref(self.repo_path, path, f"refs/heads/{branch}")
            return f"{_count(left, 'file')} not on {branch!r} ({_named(left)})" if left else ""
        held = []
        clean = is_worktree_clean(path)
        if commits := commits_on_no_branch(path):
            held.append(_describe_commits(commits))
        if not clean:
            files = uncommitted_paths(path)
            held.append(f"{_count(files, 'uncommitted file')} ({_named(files)})")
        return " and ".join(held)

    def commits_held(self, path: Path) -> str:
        """The commits on no branch that would be lost with the tree at ``path``, in words."""

        if not path.is_dir() or self.is_half_removed(path):
            return ""
        commits = commits_on_no_branch(path)
        return _describe_commits(commits) if commits else ""

    def remove_unless_held(self, path: Path, branch: str) -> str:
        """Remove the tree at ``path``, unless it holds work: then return what it holds.

        What every removal Foreman decides on goes through: the done step, its
        completion after a restart, and the reclaims. Raises ``WorktreeError``
        or ``GitError`` when it cannot be checked, or is still there after.
        """

        if path.is_dir():
            if held := self.work_held(path, branch):
                return held
            if self.is_half_removed(path):
                self.delete_half_removed(path)
                return ""
        self.remove_path(path)
        if path.exists():
            raise WorktreeError(f"{path} could not be removed.")
        return ""

    def is_half_removed(self, path: Path) -> bool:
        """Whether ``path`` is a folder in the root that a removal stopped midway left.

        Either it has no ``.git``, since ``git worktree remove`` deletes in
        directory order, or its ``.git`` file names an administration folder of
        this repository that is gone: git drops that folder even when it could
        not delete the whole tree. git run in such a folder fails, or, with
        the root inside the repository, answers for the operator's checkout:
        never ask it about one. The folder alone does not prove it was a tree
        of ours: ``clear_half_removed`` reads what is in it.
        """

        if (
            not path.is_dir()
            or not self._is_inside_root(path)
            or _resolve(path) == _resolve(self.root)
        ):
            return False
        if not os.path.lexists(path / ".git"):
            return True
        named = self._named_admin_dir(path)
        return named is not None and not named.exists() and self._is_linked_to_this_repository(path)

    def clear_half_removed(self, path: Path, branch: str) -> tuple[str, ...]:
        """Finish the removal of a half-removed tree of ``branch``.

        Only when every file left in it is on the branch as it is, or ignored.
        Otherwise nothing is removed and those files are returned: they may be
        work that exists nowhere else. Raises ``GitError`` when git cannot
        compare, ``WorktreeError`` when the folder cannot be deleted.
        """

        if not self.is_half_removed(path):
            return ()
        left = work_not_in_ref(self.repo_path, path, f"refs/heads/{branch}")
        if not left:
            self.delete_half_removed(path)
        return left

    def delete_half_removed(self, path: Path) -> None:
        """Delete a half-removed tree known to be ours, with whatever it holds."""

        refuse_on_a_copy()
        shutil.rmtree(path, ignore_errors=True)
        if path.exists():
            raise WorktreeError(f"{path} is half removed and could not be deleted. Remove it.")
        self.prune_registrations()

    def prune_registrations(self) -> None:
        """Drop git's registrations for worktree directories that are gone."""

        run_git(self.repo_path, "worktree", "prune", check=False)

    def list(self) -> tuple[WorktreeEntry, ...]:
        """Return every Foreman-owned worktree git knows about, plus stray dirs."""

        if not self.repo_path.is_dir():
            raise WorktreeError(f"The project's repository is not at {self.repo_path}: the folder is not there.")
        entries: list[WorktreeEntry] = []
        seen: set[Path] = set()
        for path, branch in self._registered_worktrees():
            if not self._is_inside_root(path):
                continue
            seen.add(path)
            entries.append(
                WorktreeEntry(
                    path=path,
                    branch=branch,
                    slug=path.name,
                    exists=path.exists(),
                    is_integration=path.name == INTEGRATION_WORKTREE_NAME,
                    is_sandbox=path.name.startswith(SANDBOX_WORKTREE_PREFIX),
                )
            )
        if self.root.is_dir():
            for child in sorted(self.root.iterdir()):
                if not child.is_dir() or child.resolve() in seen:
                    continue
                entries.append(
                    WorktreeEntry(
                        path=child,
                        branch=None,
                        slug=child.name,
                        exists=True,
                        is_integration=child.name == INTEGRATION_WORKTREE_NAME,
                        is_sandbox=child.name.startswith(SANDBOX_WORKTREE_PREFIX),
                        owned=self._is_linked_to_this_repository(child)
                        or self._is_sandbox_clone(child),
                    )
                )
        return tuple(sorted(entries, key=lambda entry: entry.slug))

    # ── Internals ───────────────────────────────────────────────────────────

    def _registered_worktrees(self) -> tuple[tuple[Path, str | None], ...]:
        result = run_git(self.repo_path, "worktree", "list", "--porcelain", check=False)
        if result.returncode != 0:
            return ()
        found: list[tuple[Path, str | None]] = []
        path: Path | None = None
        branch: str | None = None
        for line in result.stdout.splitlines() + [""]:
            if line.startswith("worktree "):
                path = Path(line[len("worktree ") :])
                branch = None
            elif line.startswith("branch "):
                branch = line[len("branch ") :].removeprefix("refs/heads/")
            elif not line.strip() and path is not None:
                found.append((_resolve(path), branch))
                path = None
                branch = None
        return tuple(found)

    def _is_registered(self, path: Path) -> bool:
        target = _resolve(path)
        return any(known == target for known, _ in self._registered_worktrees())

    def _is_live_worktree(self, path: Path) -> bool:
        if not (path / ".git").exists():
            return False
        result = run_git(path, "rev-parse", "--is-inside-work-tree", check=False)
        return result.returncode == 0 and result.stdout.strip() == "true"

    def is_owned(self, path: Path) -> bool:
        """Return whether ``path`` is a git worktree of this repository.

        True for a tree git has registered, and for a directory whose ``.git``
        file still points into this repository's worktree admin area (a tree
        whose registration was pruned while the directory survived).
        """

        return (
            self._is_registered(path)
            or self._is_linked_to_this_repository(path)
            or self._is_sandbox_clone(path)
        )

    @staticmethod
    def _named_admin_dir(path: Path) -> Path | None:
        """The administration folder the ``.git`` file of ``path`` names, there or not."""

        git_file = path / ".git"
        if not git_file.is_file():
            return None
        try:
            first_line = git_file.read_text(encoding="utf-8", errors="replace").splitlines()[0]
        except (OSError, IndexError):
            return None
        if not first_line.startswith("gitdir:"):
            return None
        target = Path(first_line[len("gitdir:") :].strip())
        return target if target.is_absolute() else path / target

    def _is_linked_to_this_repository(self, path: Path) -> bool:
        target = self._named_admin_dir(path)
        if target is None:
            return False
        result = run_git(self.repo_path, "rev-parse", "--git-common-dir", check=False)
        if result.returncode != 0 or not result.stdout.strip():
            return False
        common_dir = Path(result.stdout.strip())
        if not common_dir.is_absolute():
            common_dir = self.repo_path / common_dir
        try:
            _resolve(target).relative_to(_resolve(common_dir) / "worktrees")
        except ValueError:
            return False
        return True

    def _is_inside_root(self, path: Path) -> bool:
        try:
            _resolve(path).relative_to(_resolve(self.root))
        except ValueError:
            return False
        return True

    def _checkout(self, path: Path, branch: str) -> None:
        """Move a tree that is on the wrong branch back to its own.

        Never forced: a forced checkout discards modified files, and a tree on
        the wrong branch is exactly where an agent may have left work that is
        committed nowhere. A tree with changes to tracked files, or on a
        commit that is on no branch, is left alone and reported, so a person
        decides what happens to them.
        """

        status = run_git(path, "status", "--porcelain", "--untracked-files=no", check=False)
        if status.returncode != 0 or status.stdout.strip():
            current = worktree_branch(path) or "a detached commit"
            raise WorktreeError(
                f"Worktree {path} is on {current} instead of {branch!r} and has "
                "uncommitted changes. Commit or discard them there, then run again."
            )
        commits = commits_on_no_branch(path)
        if commits:
            raise WorktreeError(
                f"Worktree {path} is on a detached commit instead of {branch!r} and holds "
                f"{_describe_commits(commits)}. {keep_advice(path)}, then run again."
            )
        if branch_exists(self.repo_path, branch):
            args = ("checkout", branch)
        else:
            args = ("checkout", "-b", branch, self.project.default_branch)
        try:
            run_git(path, *args)
        except GitError as exc:
            raise WorktreeError(
                f"Worktree {path} could not be moved to branch {branch!r}: {exc}"
            ) from exc

    def _link_shared_paths(self, path: Path) -> None:
        """Symlink the operator checkout's untracked tooling into a new worktree.

        A worktree is a clean checkout, so it has none of the ignored local
        build state a test command needs — a virtualenv, ``node_modules``. The
        ``worktree_link_paths`` setting names the repository-relative paths to
        link back to the operator's checkout so the project's own
        ``test_command`` keeps working inside a worktree.
        """

        refuse_on_a_copy()
        for name in _link_paths(self.project):
            source = self.repo_path / name
            target = path / name
            if not source.exists() or target.exists() or target.is_symlink():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.symlink(source.resolve(), target)
            except OSError as exc:  # pragma: no cover - platform dependent
                raise WorktreeError(
                    f"Could not link {name!r} into worktree {path}: {exc}"
                ) from exc

    # ── Per-worktree environment ────────────────────────────────────────────

    def _run_setup_command(self, path: Path) -> bool:
        """Build this worktree's own environment, once per tree.

        ``worktree_link_paths`` shares the operator's tooling with a worktree;
        this builds the tree its *own*. The command runs with the worktree as
        its working directory, so a project can create a virtualenv, install
        dependencies, or seed a fixture database that belongs to this tree
        alone, and a test run inside it stops depending on whatever state the
        operator's checkout happens to be in.

        Returns whether the command ran. It is skipped when the tree's marker
        already records the same command, which makes reuse across gates,
        quota pauses, and engine restarts free. Changing the setting
        re-provisions every tree on its next visit.
        """

        refuse_on_a_copy()
        command = _setup_command(self.project)
        marker = self._setup_marker_path(path)
        if not command:
            # Clearing the setting must not leave a stale marker behind that
            # would suppress a later command with the same fingerprint.
            if marker is not None and marker.exists():
                marker.unlink(missing_ok=True)
            return False
        fingerprint = _fingerprint(command)
        if marker is not None and _read_marker(marker) == fingerprint:
            return False

        # The setup command runs the branch's code (install scripts, build hooks): no
        # FOREMAN_DB (FOR-101), and the mark of an agent's step, so that ``foreman``
        # refuses a person's commands in it, as in the project's tests (FOR-357).
        env = without_database_env(os.environ)
        env.update(
            {
                "FOREMAN_WORKTREE_PATH": str(path),
                "FOREMAN_REPO_PATH": str(self.repo_path),
                "FOREMAN_WORKTREE_BRANCH": worktree_branch(path) or "",
                "FOREMAN_DEFAULT_BRANCH": self.project.default_branch,
                AGENT_STEP_ENV: "1",
            }
        )
        timeout = _setup_timeout(self.project)
        try:
            result = subprocess.run(
                ["bash", "-lc", command],
                cwd=path,
                env=env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout if timeout > 0 else None,
            )
        except subprocess.TimeoutExpired as exc:
            raise WorktreeError(
                f"worktree_setup_command timed out after {timeout}s in {path}. "
                f"Raise worktree_setup_timeout_seconds or simplify the command. "
                f"Command: {command}"
            ) from exc
        except OSError as exc:  # pragma: no cover - platform dependent
            raise WorktreeError(
                f"Could not run worktree_setup_command in {path}: {exc}"
            ) from exc

        if result.returncode != 0:
            tail = _output_tail(result.stdout, result.stderr)
            # The marker stays unwritten, so the next visit retries setup. The
            # tree is left in place for the operator to inspect.
            raise WorktreeError(
                f"worktree_setup_command failed with exit code {result.returncode} in "
                f"{path}. The worktree has no usable environment, so no step ran in "
                f"it. Command: {command}\n{tail}"
            )
        if marker is not None:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(fingerprint, encoding="utf-8")
        return True

    def admin_dir(self, path: Path) -> Path | None:
        """Return a worktree's git admin directory, or None if it has none.

        For a worktree this is ``<repo>/.git/worktrees/<name>``: private to the
        tree, outside it, and removed by ``git worktree remove``. A tree that
        is gone has none: git is run inside the tree, and with several tasks
        at once another task may remove its own tree at any moment, so a
        directory that is not there, or vanishes while git starts, gives None
        rather than an error. So does a tree with no ``.git``, where git would
        answer for the repository around it. When git cannot be started for a
        tree that is there (no process or file handle left), that is a
        ``WorktreeError``: None would read as "never set up".
        """

        if not os.path.lexists(path / ".git"):
            return None
        try:
            result = run_git(path, "rev-parse", "--absolute-git-dir", check=False)
        except OSError as exc:
            if not path.is_dir():
                return None
            raise WorktreeError(f"Could not run git in worktree {path}: {exc}") from exc
        if result.returncode != 0:
            return None
        admin_dir = result.stdout.strip()
        return Path(admin_dir) if admin_dir else None

    def _setup_marker_path(self, path: Path) -> Path | None:
        """Return the setup marker inside this worktree's git admin directory."""

        admin_dir = self.admin_dir(path)
        return None if admin_dir is None else admin_dir / SETUP_MARKER_NAME

    def last_used_at(self, path: Path) -> float:
        """Return when this worktree was last worked in, as a POSIX timestamp.

        Git rewrites the tree's private index on every checkout, commit, and
        status, so the index mtime tracks engine activity in that tree far more
        closely than anything Foreman persists. Falls back to the directory
        itself, then to 0 so an unreadable tree sorts as the oldest and is
        reclaimed first. A half-removed tree is 0 too: nobody works in it.
        """

        if self.is_half_removed(path):
            return 0.0
        admin_dir = self.admin_dir(path)
        for candidate in ((admin_dir / "index") if admin_dir else None, path):
            if candidate is None:
                continue
            try:
                return candidate.stat().st_mtime
            except OSError:
                continue
        return 0.0


def _setup_command(project: Project) -> str:
    """Return the project's ``worktree_setup_command``, if any."""

    return _settings(project).worktree_setup_command.strip()


def _setup_timeout(project: Project) -> int:
    """Return the wall-clock cap for ``worktree_setup_command`` in seconds."""

    return _settings(project).worktree_setup_timeout_seconds


def _fingerprint(command: str) -> str:
    """Return the marker contents identifying one setup command."""

    return hashlib.sha256(command.encode("utf-8")).hexdigest()


def _read_marker(marker: Path) -> str | None:
    try:
        return marker.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _output_tail(stdout: str | None, stderr: str | None) -> str:
    """Return the tail of a failed setup command's output, for the error."""

    combined = "\n".join(part for part in (stdout or "", stderr or "") if part.strip())
    combined = combined.strip()
    if len(combined) > _SETUP_OUTPUT_TAIL_CHARS:
        return "…" + combined[-_SETUP_OUTPUT_TAIL_CHARS:]
    return combined


def _link_paths(project: Project) -> tuple[str, ...]:
    """Return the validated ``worktree_link_paths`` setting."""

    return _settings(project).worktree_link_paths


def _settings(project: Project) -> ProjectSettings:
    """Return the project's typed settings; an invalid one is a worktree error.

    Callers of this module handle ``WorktreeError``, and a setting that
    cannot be read is the same kind of problem to them as a tree that cannot
    be made.
    """

    try:
        return settings_of(project)
    except SettingsError as exc:
        raise WorktreeError(f"Project {project.id!r} has invalid settings: {exc}") from exc


def _named(items: Sequence[str]) -> str:
    """The first few of ``items``, and how many more there are."""

    return ", ".join(items[:5]) + (f" and {len(items) - 5} more" if len(items) > 5 else "")


def _count(items: Sequence[str], noun: str) -> str:
    return f"{len(items)} {noun}{'' if len(items) == 1 else 's'}"


def _describe_commits(commits: Sequence[str]) -> str:
    return f"{_count(commits, 'commit')} on no branch ({_named(commits)})"


def keep_advice(path: str | Path) -> str:
    """How a person keeps the commits only the tree at ``path`` holds."""

    return f"To keep the commits, put them on a branch: git -C {shlex.quote(str(path))} branch <name>"


def _resolve(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:  # pragma: no cover - defensive
        return path


@dataclass(frozen=True, slots=True)
class ReclaimOutcome:
    """What enforcing ``max_live_worktrees`` did on one ``ensure`` call."""

    limit: int
    live_before: int
    live_after: int
    reclaimed: tuple[WorktreeEntry, ...] = ()
    #: Trees that were over the limit but held work that is on no branch
    #: (``WorktreeManager.work_held``), so removing them would have destroyed
    #: it: each says what it ``holds``. They are the reason a project can
    #: sit above its cap.
    retained_dirty: tuple[WorktreeEntry, ...] = ()
    #: Trees over the limit whose task holds a lease or has a running run:
    #: another task of the project is working in them (ADR-0051), clean or
    #: not, so they are never taken.
    retained_in_use: tuple[WorktreeEntry, ...] = ()
    #: Trees over the limit that are still there because looking at them or
    #: removing them failed, each with the error.
    failed: tuple[tuple[WorktreeEntry, str], ...] = ()

    @property
    def over_limit(self) -> bool:
        """Whether the cap could not be met without destroying unmerged work."""

        return self.limit > 0 and self.live_after > self.limit


def max_live_worktrees(project: Project) -> int:
    """Return the project's ceiling on live task worktrees. 0 means unlimited."""

    return _settings(project).max_live_worktrees


def enforce_worktree_limit(
    store: ForemanStore,
    project: Project,
    *,
    keep_slug: str,
    in_use: Collection[str],
    manager: WorktreeManager | None = None,
) -> ReclaimOutcome:
    """Reclaim worktrees so ``keep_slug`` can exist without breaching the cap.

    Without this, a project accumulates one full checkout per task that ever
    started and paused, and nothing ever gives the disk back until an operator
    runs ``foreman worktree prune``. The policy:

    - the integration tree, ``keep_slug`` (the task about to run) and the
      trees of the tasks in ``in_use`` (task ids: the tasks that hold a lease
      or have a running run, ``ForemanStore.task_ids_in_use``) are never
      reclaimed, clean or not: with several tasks of a project running at
      once (ADR-0051), an agent may be working in any of them,
    - trees of done, cancelled, or vanished tasks go first — nothing wants
      them,
    - then the least recently used of the rest,
    - **a tree that holds work on no branch is never reclaimed**, its task
      finished or not: uncommitted changes, or a commit made with HEAD
      detached. Removing the tree would destroy it. A project whose
      trees are all so therefore stays above its cap, and the caller reports
      that rather than silently discarding an agent's unfinished work,
    - a half-removed tree (``is_half_removed``) of a task is cleared when all
      it still holds is on the task's branch, and is kept otherwise,
    - a tree that is there and whose check or removal fails is reported in
      ``failed``, and the next one is tried.

    Reclaiming is safe for everything else because a clean tree holds nothing
    the branch does not: the next visit recreates it from the same branch.
    """

    manager = manager or WorktreeManager(project)
    limit = max_live_worktrees(project)
    tasks = store.list_tasks(project_id=project.id)
    branches = _branches_by_slug(tasks)
    task_ids = _task_ids_by_slug(tasks)
    # A half-removed tree loses its registration at the next `git worktree
    # prune`, so one at a task's own path is taken for that task's.
    entries = [
        entry
        for entry in manager.list()
        if not entry.is_integration
        and not entry.is_sandbox
        and (entry.owned or (entry.slug in branches and manager.is_half_removed(entry.path)))
    ]
    live_before = sum(1 for entry in entries if entry.exists)
    if limit <= 0:
        return ReclaimOutcome(
            limit=limit, live_before=live_before, live_after=live_before
        )

    # The task about to run counts against the cap whether or not its tree is
    # on disk yet: the point is to make room *for* it.
    live_after = live_before + (
        0 if any(e.slug == keep_slug and e.exists for e in entries) else 1
    )

    disposable = _disposable_slugs(tasks, entries)
    in_use_ids = set(in_use)
    in_use_slugs = _slugs_of(task for task in tasks if task.id in in_use_ids)
    retained_in_use = [
        entry
        for entry in entries
        if entry.exists and entry.slug != keep_slug and entry.slug in in_use_slugs
    ]
    candidates = sorted(
        (
            entry
            for entry in entries
            if entry.slug != keep_slug and entry.slug not in in_use_slugs
        ),
        key=lambda entry: (
            entry.slug not in disposable,
            manager.last_used_at(entry.path),
        ),
    )

    reclaimed: list[WorktreeEntry] = []
    retained: list[WorktreeEntry] = []
    failed: list[tuple[WorktreeEntry, str]] = []
    for entry in candidates:
        if live_after <= limit:
            break
        # With several tasks at once (ADR-0051), another task may remove its
        # own tree between the listing and now. A tree that is gone is
        # skipped: never reclaimed (there is nothing to give back, and its
        # task's path is not ours to forget) and never an error. If it was
        # there when listed, it no longer takes room.
        if not entry.path.is_dir():
            if entry.exists:
                live_after -= 1
            continue
        try:
            holds = manager.remove_unless_held(
                entry.path, branches.get(entry.slug) or entry.branch or ""
            )
            if holds:
                retained.append(replace(entry, holds=holds, task_id=task_ids.get(entry.slug)))
                continue
        except (WorktreeError, GitError, OSError) as exc:
            if entry.path.is_dir():
                failed.append((entry, str(exc)))
            elif entry.exists:
                live_after -= 1
            continue
        reclaimed.append(entry)
        if entry.exists:
            live_after -= 1

    _forget_reclaimed_paths(store, project, reclaimed)
    return ReclaimOutcome(
        limit=limit,
        live_before=live_before,
        live_after=live_after,
        reclaimed=tuple(reclaimed),
        retained_dirty=tuple(retained),
        retained_in_use=tuple(retained_in_use) if live_after > limit else (),
        failed=tuple(failed),
    )


def _slugs_of(tasks: Iterable[Task]) -> set[str]:
    slugs: set[str] = set()
    for task in tasks:
        try:
            slugs.add(task_slug(task))
        except WorktreeError:  # pragma: no cover - defensive
            continue
    return slugs


def _branches_by_slug(tasks: Iterable[Task]) -> dict[str, str]:
    branches: dict[str, str] = {}
    for task in tasks:
        try:
            branches[task_slug(task)] = (task.branch_name or "").strip()
        except WorktreeError:  # pragma: no cover - defensive
            continue
    return branches


def _task_ids_by_slug(tasks: Iterable[Task]) -> dict[str, str]:
    ids: dict[str, str] = {}
    for task in tasks:
        try:
            ids[task_slug(task)] = task.id
        except WorktreeError:  # pragma: no cover - defensive
            continue
    return ids


def _disposable_slugs(tasks: list[Task], entries: list[WorktreeEntry]) -> set[str]:
    """Return the slugs of trees no live task claims any more."""

    claimed = _slugs_of(task for task in tasks if task.status not in {"done", "cancelled"})
    return {entry.slug for entry in entries if entry.slug not in claimed}


def _forget_reclaimed_paths(
    store: ForemanStore,
    project: Project,
    reclaimed: list[WorktreeEntry],
) -> None:
    """Clear ``worktree_path`` on tasks whose tree was just reclaimed.

    A task keeps its branch and its place in the workflow; only the checkout
    went away, and the next visit makes a new one from the same branch.
    """

    if not reclaimed:
        return
    removed_paths = {str(entry.path) for entry in reclaimed}
    for task in store.list_tasks(project_id=project.id):
        if task.worktree_path and task.worktree_path in removed_paths:
            # That column alone: the row may have changed since it was listed.
            store.clear_task_worktree(task.id, task.worktree_path)


def prune_project_worktrees(
    store: ForemanStore,
    project: Project,
) -> tuple[tuple[WorktreeEntry, ...], tuple[WorktreeEntry, ...]]:
    """Remove worktrees no task needs any more.

    Returns ``(removed, kept)``. A worktree is removed when it belongs to a
    task that is done or cancelled, or when no task in the project claims it
    any more (a task that was deleted). The integration worktree and the
    worktrees of live tasks stay, and so does any directory under the root
    that is not a git worktree of this repository: the root is a setting, and
    a wrong value must not turn prune into a recursive delete of someone
    else's files. So does one that holds work on no branch, or that cannot be
    checked: its ``holds`` says which (``WorktreeManager.work_held``).
    """

    manager = WorktreeManager(project)
    manager.prune_registrations()
    slugs_to_keep: set[str] = set()
    # A sprint's check tree is kept while the sprint is active: its check
    # may be running in it (``check_tree``), and it is removed when it ends.
    for sprint in store.list_sprints(project.id):
        if sprint.status == "active":
            slugs_to_keep.add(SPRINT_CHECK_PREFIX + (_SLUG_SAFE.sub("-", sprint.id).strip("-.") or "sprint"))
    tasks = store.list_tasks(project_id=project.id)
    branches = _branches_by_slug(tasks)
    task_ids = _task_ids_by_slug(tasks)
    for task in tasks:
        if task.status in {"done", "cancelled"}:
            continue
        try:
            slugs_to_keep.add(task_slug(task))
        except WorktreeError:  # pragma: no cover - defensive
            continue

    removed: list[WorktreeEntry] = []
    kept: list[WorktreeEntry] = []
    for entry in manager.list():
        # A sandbox belongs to its task: ``_sandbox-<slug>`` is kept while the
        # task is live, since a review may be running in it.
        slug = entry.slug.removeprefix(SANDBOX_WORKTREE_PREFIX) if entry.is_sandbox else entry.slug
        if entry.is_integration or slug in slugs_to_keep or not entry.owned:
            kept.append(entry)
            continue
        if entry.is_sandbox:
            manager.remove_path(entry.path)
        else:
            try:
                holds = manager.remove_unless_held(
                    entry.path, branches.get(entry.slug) or entry.branch or ""
                )
            except (WorktreeError, GitError, OSError) as exc:
                holds = f"what could not be checked or removed: {exc}"
            if holds:
                kept.append(replace(entry, holds=holds, task_id=task_ids.get(entry.slug)))
                continue
        removed.append(entry)
    # Forget the paths that no longer exist, so no task goes on naming a
    # directory a person cannot open.
    removed_paths = {str(entry.path) for entry in removed}
    for task in store.list_tasks(project_id=project.id):
        if task.worktree_path and task.worktree_path in removed_paths:
            # That column alone: the row may have changed since it was listed.
            store.clear_task_worktree(task.id, task.worktree_path)
    return tuple(removed), tuple(kept)
