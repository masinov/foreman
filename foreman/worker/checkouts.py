"""A worker's own copies of the repositories it works on (ADR-0047 section 6).

A worker with a disk of its own keeps one clone for each project and one
checkout for each task. It fetches what a step works on from the server as a
git bundle and sends the step's commits back as one. It holds no forge
credential and never talks to a forge: the server does.

A step works in one of two ways (``repo.transport``):

- **on the task's branch:** a worktree of the clone that stays between the
  task's steps, as the agent's session does. What the step commits is sent
  to the server when it ends.
- **on a copy of a commit:** a clone of its own, made for the step and
  removed with it. Nothing comes back. A sandboxed review works this way.
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from ..domain.errors import ForemanError
from ..domain.given import MESSAGE, PromptPart, message_after
from ..repo.git import GitError, head_sha, is_ancestor, run_git
from ..repo.transport import (
    INCOMING_REF_PREFIX,
    MAX_HAVE,
    MODE_BRANCH,
    MergeTarget,
    take_bundle_heads,
    write_bundle,
)
from ..runner import AgentRunConfig
from .http import ServerRefused, download, upload


#: The name of the part a worker adds about files its checkout left with conflict markers.
CONFLICT_NOTE_PART = "worker_conflict_note"
#: The name of the part a worker adds naming the ref holding the default branch commit to merge.
MERGE_TARGET_NOTE_PART = "worker_merge_target_note"


class CheckoutError(ForemanError):
    """A step's checkout could not be made, or its commits could not be sent. The message says why."""


class BundleTransport(Protocol):
    """How bundles travel between this worker and its server."""

    def fetch(self, step: "StepKey", have: list[str], dest: Path) -> bool: ...

    def send(self, step: "StepKey", source: Path) -> dict[str, Any]: ...


@dataclass(frozen=True)
class StepKey:
    """One step, and what its worker proves it holds it with."""

    step_id: str
    token: str
    fencing: int


class ServerTransport:
    """Bundles over the worker protocol's own routes."""

    def __init__(self, server: str) -> None:
        self.server = server.rstrip("/")

    def fetch(self, step: StepKey, have: list[str], dest: Path) -> bool:
        return download(
            self.server,
            f"/worker/steps/{step.step_id}/repository",
            {"fencing": step.fencing, "have": have},
            step.token,
            dest,
        )

    def send(self, step: StepKey, source: Path) -> dict[str, Any]:
        return upload(
            self.server,
            f"/worker/steps/{step.step_id}/commits?fencing={step.fencing}",
            source,
            step.token,
        )


def _slug(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in name).strip(".-")
    return cleaned[:80] or "x"


class Checkout:
    """Where one step works on this machine."""

    def __init__(
        self,
        *,
        path: Path,
        clone: Path,
        step: StepKey,
        transport: BundleTransport,
        branch: str | None,
        base: str,
        temp_dir: Path | None = None,
        conflicted: tuple[str, ...] = (),
        merge_target: MergeTarget | None = None,
    ) -> None:
        self.path = path
        self._clone = clone
        self._step = step
        self._transport = transport
        #: The branch whose commits go back, or ``None`` for a copy.
        self.branch = branch
        #: Where the server has the branch.
        self.base = base
        self._temp_dir = temp_dir
        #: Files that carry conflict markers: uncommitted changes of an earlier
        #: step, put back on a branch that had moved under them.
        self.conflicted = conflicted
        #: The default branch commit fetched for conflict resolution, when the
        #: engine handed this step a conflict against the default branch.
        self.merge_target = merge_target

    def _merge_target_already_in_head(self) -> bool:
        if self.merge_target is None:
            return False
        try:
            current = head_sha(self.path)
            return bool(current) and is_ancestor(self.path, self.merge_target.commit, current)
        except GitError:
            return False

    def configure(self, config: AgentRunConfig) -> AgentRunConfig:
        """The step as it runs here: in this checkout, its sandbox drawn around this machine's paths."""

        sandbox = config.sandbox
        if sandbox is not None:
            # The server drew the policy around its own disk. Here the
            # step reads its copy and nothing else of this person's home.
            self._temp_dir = Path(tempfile.mkdtemp(prefix="fm-step-"))
            sandbox = replace(
                sandbox,
                deny_roots=(Path.home().resolve(),),
                read_paths=(self.path.resolve(),),
                temp_dir=self._temp_dir,
            )
        prompt = config.prompt
        #: What this checkout added to the step's text, each a part the
        #: worker reports back (``agent.given_part``): the server writes it
        #: with the run's record of what it was given (``engine/step_given.py``).
        added: list[PromptPart] = []
        if self.conflicted:
            note = PromptPart(
                CONFLICT_NOTE_PART,
                "Note from the worker's machine: this checkout held uncommitted "
                "changes of an earlier step that was stopped, and the task's branch has moved "
                "since. The changes were put back on the branch's new commit, and these files "
                "now carry conflict markers (<<<<<<<) to resolve before anything else: "
                f"{', '.join(self.conflicted)}. The changes as they were are the latest entry "
                "of `git stash list`.",
                place=MESSAGE,
            )
            # Placed by the function every prompt's text is built by.
            prompt = message_after(prompt, note.text)
            added.append(note)
        if self.merge_target is not None and not self._merge_target_already_in_head():
            target = self.merge_target
            note = PromptPart(
                MERGE_TARGET_NOTE_PART,
                f"Note from the worker's machine: this checkout has no local {target.branch!r} "
                f"branch. Foreman fetched {target.branch!r} at {target.commit} (the commit the "
                f"engine tried to merge) under {target.ref!r}. Run `git merge {target.ref}` to "
                "merge that exact commit and resolve the conflict.",
                place=MESSAGE,
            )
            prompt = message_after(prompt, note.text)
            added.append(note)
        self.added = tuple(added)
        return replace(config, working_dir=self.path, sandbox=sandbox, prompt=prompt)

    def send_commits(self) -> bool:
        """Send what the step committed on the task's branch. False when there was nothing."""

        if self.branch is None:
            return False
        try:
            tip = head_sha(self._clone, f"refs/heads/{self.branch}")
            if not tip or tip == self.base:
                return False
            if not is_ancestor(self._clone, self.base, tip):
                raise CheckoutError(
                    f"The branch {self.branch} was rewritten on this worker: the server's "
                    f"commit {self.base[:12]} is not in its history any more. Nothing was sent; "
                    f"the work is in {self.path}."
                )
            have = [self.base]
            if self.merge_target is not None and self.merge_target.commit != tip:
                have.append(self.merge_target.commit)
            with tempfile.TemporaryDirectory(prefix="fm-bundle-") as scratch:
                bundle = Path(scratch) / "commits.bundle"
                if not write_bundle(
                    self._clone, tip, bundle, name=f"send-{self._step.step_id}", have=have
                ):
                    return False
                self._transport.send(self._step, bundle)
        except GitError as exc:
            raise CheckoutError(f"The step's commits could not be packed: {exc}") from exc
        except ServerRefused as exc:
            raise CheckoutError(
                f"The server did not take the step's commits: {exc} They are still in "
                f"{self.path} and go with the task's next step."
            ) from exc
        self.base = tip
        return True

    def close(self) -> None:
        """A copy goes with its step; a task's checkout stays for the next one."""

        if self._temp_dir is not None:
            remove_tree(self._temp_dir, missing_ok=True)
        if self.branch is None:
            remove_tree(self.path, missing_ok=True)


def remove_tree(path: Path, *, missing_ok: bool = False) -> None:
    """Remove a directory and what is in it, read-only files too.

    Git writes its objects read-only, and Windows refuses to delete a
    read-only file: the file is made writable and tried again. With
    ``missing_ok`` (a clean-up) what still cannot be removed is left.
    """

    def writable_then_again(function, name, error) -> None:
        try:
            os.chmod(name, stat.S_IWRITE | stat.S_IREAD)
            function(name)
        except OSError:
            if not missing_ok:
                raise error from None

    if missing_ok and not Path(path).exists():
        return
    shutil.rmtree(path, onexc=writable_then_again)


class Checkouts:
    """This worker's clones and checkouts, under one directory."""

    def __init__(self, root: Path, transport: BundleTransport) -> None:
        self.root = Path(root)
        self.transport = transport

    def clone_path(self, project_id: str) -> Path:
        return self.root / "repos" / f"{_slug(project_id)}.git"

    def task_path(self, project_id: str, task_id: str) -> Path:
        return self.root / "work" / _slug(project_id) / _slug(task_id)

    def copy_path(self, project_id: str, task_id: str) -> Path:
        return self.root / "copies" / _slug(project_id) / _slug(task_id)

    def open(
        self,
        *,
        step: StepKey,
        project_id: str,
        task_id: str,
        repository: Mapping[str, Any],
    ) -> Checkout:
        """Make this step's checkout at the commit the server names."""

        head = str(repository.get("head") or "")
        if not head:
            raise CheckoutError("The server named no commit for this step.")
        is_branch = repository.get("mode") == MODE_BRANCH and bool(repository.get("branch"))
        merge_target = MergeTarget.from_mapping(repository.get("merge_target")) if is_branch else None
        try:
            clone = self._clone(project_id, repository.get("identity") or {})
            if merge_target is not None:
                valid = run_git(clone, "check-ref-format", merge_target.ref, check=False)
                if valid.returncode != 0:
                    raise CheckoutError(
                        f"The server named an invalid merge target ref {merge_target.ref!r}."
                    )
            extra = ((merge_target.ref, merge_target.commit),) if merge_target is not None else ()
            self._hold(clone, step, head, task_id, extra=extra)
            if is_branch:
                branch = str(repository["branch"])
                path, conflicted = self._task_checkout(clone, project_id, task_id, branch, head)
            else:
                branch, conflicted = None, ()
                path = self._copy(clone, project_id, task_id, head, repository.get("identity") or {})
            self._write_context(path, repository)
        except GitError as exc:
            raise CheckoutError(f"The step's checkout could not be made: {exc}") from exc
        except ServerRefused as exc:
            raise CheckoutError(f"The step's commit could not be fetched from the server: {exc}") from exc
        except OSError as exc:
            raise CheckoutError(f"The step's checkout could not be written: {exc}") from exc
        return Checkout(
            path=path,
            clone=clone,
            step=step,
            transport=self.transport,
            branch=branch,
            base=head,
            conflicted=conflicted,
            merge_target=merge_target,
        )

    # The clone ---------------------------------------------------------------

    def _clone(self, project_id: str, identity: Mapping[str, Any]) -> Path:
        clone = self.clone_path(project_id)
        if not (clone / "HEAD").is_file():
            clone.mkdir(parents=True, exist_ok=True)
            run_git(clone, "init", "--bare", "--quiet")
            # The files here are the server's, byte for byte: Git for Windows
            # would otherwise rewrite line ends on the way out and in. Its
            # paths also pass the 260 characters Windows once stopped at.
            run_git(clone, "config", "core.autocrlf", "false")
            run_git(clone, "config", "core.longpaths", "true")
        self._identify(clone, identity)
        return clone

    @staticmethod
    def _identify(repo: Path, identity: Mapping[str, Any]) -> None:
        for key in ("name", "email"):
            value = str(identity.get(key) or "").strip()
            if value:
                run_git(repo, "config", f"user.{key}", value)

    @staticmethod
    def _has(clone: Path, sha: str) -> bool:
        return run_git(clone, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0

    def _hold(
        self,
        clone: Path,
        step: StepKey,
        head: str,
        task_id: str,
        *,
        extra: Sequence[tuple[str, str]] = (),
    ) -> None:
        """Have ``head`` and every commit in ``extra`` in the clone, fetching what is missing."""

        needed = list(dict.fromkeys([head, *(sha for _, sha in extra)]))
        temp_refs: list[str] = []
        try:
            if any(not self._has(clone, sha) for sha in needed):
                listed = run_git(
                    clone, "for-each-ref", "--sort=-committerdate", "--format=%(objectname)", check=False
                ).stdout.split()
                have = list(dict.fromkeys(listed))[:MAX_HAVE]
                with tempfile.TemporaryDirectory(prefix="fm-bundle-") as scratch:
                    bundle = Path(scratch) / "step.bundle"
                    if self.transport.fetch(step, have, bundle):
                        _, temp_refs = take_bundle_heads(clone, bundle, name=f"fetch-{step.step_id}")
                for sha in needed:
                    if not self._has(clone, sha):
                        raise CheckoutError(
                            f"The server's bundle did not carry the step's commit {sha[:12]}."
                        )
            # Kept under durable refs so the commits are never collected
            # and are named as held the next time.
            run_git(clone, "update-ref", f"{INCOMING_REF_PREFIX}{_slug(task_id)}", head)
            for ref, sha in extra:
                run_git(clone, "update-ref", ref, sha)
        finally:
            for ref in temp_refs:
                run_git(clone, "update-ref", "-d", ref, check=False)

    # A task's checkout -----------------------------------------------------------

    def _task_checkout(
        self, clone: Path, project_id: str, task_id: str, branch: str, head: str
    ) -> tuple[Path, tuple[str, ...]]:
        """The task's checkout at the server's commit, and the files left in conflict."""

        path = self.task_path(project_id, task_id)
        if not (path / ".git").exists():
            if path.exists():
                raise CheckoutError(f"{path} exists and is not a checkout of Foreman's. Remove it.")
            path.parent.mkdir(parents=True, exist_ok=True)
            run_git(clone, "worktree", "prune")
            run_git(clone, "worktree", "add", "--quiet", "-B", branch, str(path), head)
            return path, ()
        local = head_sha(path)
        if local == head:
            return path, ()
        if local and is_ancestor(path, head, local):
            # Commits of an earlier step that the server did not take (it
            # was stopped, or the connection failed): they go with this one.
            return path, ()
        clean = run_git(path, "status", "--porcelain").stdout == ""
        if local and not is_ancestor(path, local, head):
            if not clean:
                raise CheckoutError(
                    f"The task's checkout {path} has commits the server does not have, on a "
                    "history the server's branch does not continue, and uncommitted changes. "
                    "Foreman will not choose: save what is needed and remove the checkout."
                )
            # The server's branch is the task's. What was here is kept under a ref.
            run_git(clone, "update-ref", f"refs/foreman/kept/{_slug(task_id)}-{local[:12]}", local)
            run_git(path, "checkout", "--quiet", "-B", branch, head)
            return path, ()
        moved = run_git(path, "merge", "--ff-only", "--quiet", head, check=False)
        if moved.returncode == 0:
            return path, ()
        problem = (
            f"The task's checkout {path} could not be moved to the server's commit "
            f"{head[:12]}: {moved.stderr or moved.stdout}"
        )
        if clean:
            raise CheckoutError(problem)
        return path, self._move_with_changes(path, head, problem)

    @staticmethod
    def _move_with_changes(path: Path, head: str, problem: str) -> tuple[str, ...]:
        """Move a checkout that holds uncommitted changes forward, and put them back.

        A step that was stopped (a time limit, a person's Stop, a lost
        worker) leaves its uncommitted work here, and the branch may move on
        the server before the task's next step: the project's main branch was
        merged into it. The work is the task's, so it is carried: set aside,
        the checkout moved, and put back. Where the two changed the same
        lines the files are left with conflict markers, named in the answer,
        and the changes as they were stay in the stash.
        """

        def stash_tip() -> str:
            return run_git(path, "rev-parse", "--quiet", "--verify", "refs/stash", check=False).stdout

        before = stash_tip()
        run_git(
            path,
            *("-c", "user.name=Foreman", "-c", "user.email=foreman@localhost"),
            *("stash", "push", "--quiet", "-m", "foreman: uncommitted work of an earlier step"),
            check=False,
        )
        if stash_tip() == before:
            # Nothing git could set aside (files it does not track are in the way).
            raise CheckoutError(problem)
        moved = run_git(path, "merge", "--ff-only", "--quiet", head, check=False)
        if moved.returncode != 0:
            run_git(path, "stash", "pop", "--quiet", check=False)
            raise CheckoutError(problem)
        if run_git(path, "stash", "pop", "--quiet", check=False).returncode == 0:
            return ()
        conflicted = tuple(
            run_git(path, "diff", "--name-only", "--diff-filter=U", check=False).stdout.split("\n")
        )
        conflicted = tuple(name for name in conflicted if name)
        if not conflicted:
            raise CheckoutError(
                f"The task's checkout {path} was moved to the server's commit {head[:12]}, but "
                "the uncommitted changes of an earlier step could not be put back. They are "
                "the latest entry of `git stash list` there."
            )
        # The files keep their markers; the index is as the commit has it, so
        # the step sees changed files and not a merge in progress.
        run_git(path, "reset", "--quiet")
        return conflicted

    # A copy --------------------------------------------------------------------

    def _copy(
        self, clone: Path, project_id: str, task_id: str, head: str, identity: Mapping[str, Any]
    ) -> Path:
        path = self.copy_path(project_id, task_id)
        if path.exists():
            remove_tree(path)
        path.mkdir(parents=True)
        try:
            run_git(path, "init", "--quiet")
            run_git(
                path, "fetch", "--quiet", "--no-tags", str(clone),
                f"{INCOMING_REF_PREFIX}{_slug(task_id)}",
            )  # fmt: skip
            self._identify(path, identity)
            run_git(path, "checkout", "--quiet", "--detach", head)
        except GitError:
            remove_tree(path, missing_ok=True)
            raise
        return path

    # The engine's context files ----------------------------------------------------

    @staticmethod
    def _write_context(path: Path, repository: Mapping[str, Any]) -> None:
        directory = str(repository.get("context_dir") or "").strip()
        files = repository.get("context_files")
        if not directory or not isinstance(files, dict):
            return
        root = (path / directory).resolve()
        if path.resolve() not in root.parents:
            return
        for name, text in files.items():
            target = (root / str(name)).resolve()
            if root not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(text), encoding="utf-8")
