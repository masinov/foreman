"""A repository on its way to a worker and back (ADR-0047 section 6).

Only the server talks to the forge. A worker fetches what it needs from the
server and sends its commits to the server, both as git bundles: a bundle is
a file, so it travels over the worker protocol's own connection and needs no
git server, no forge credential and no second port.

Three things happen here, on either side:

- ``write_bundle`` packs a commit and its history, without what the other
  side says it already has.
- ``take_bundle`` reads a bundle into a repository, under a ref of Foreman's
  own. Every object is checked as it is read (``fetch.fsckObjects``); nothing
  of the bundle is run.
- ``apply_commits`` is the server's: it accepts a worker's bundle only when
  it moves the task's branch forward from where it is.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .git import GitError, head_sha, is_ancestor, run_git

#: Refs of Foreman's own, outside ``refs/heads``: a branch is never moved by
#: reading a bundle.
OUTGOING_REF_PREFIX = "refs/foreman/out/"
INCOMING_REF_PREFIX = "refs/foreman/in/"
#: The default branch commit sent to a worker so a developer can resolve a conflict against it.
BASE_REF_PREFIX = "refs/foreman/base/"

#: The largest bundle the server takes from a worker.
MAX_BUNDLE_BYTES = 2 * 1024 * 1024 * 1024
#: The most commits a worker names as already held.
MAX_HAVE = 500
#: The most a step's context files weigh, together.
MAX_CONTEXT_BYTES = 4 * 1024 * 1024

#: A step works on the task's branch and its commits come back.
MODE_BRANCH = "branch"
#: A step works on a copy of a commit; nothing comes back (a sandboxed review).
MODE_COPY = "copy"


class TransportError(GitError):
    """A bundle could not be written, read or accepted. The message says why."""


def _ref_part(name: str) -> str:
    """A name safe as one part of a ref."""

    cleaned = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in name).strip(".-")
    return cleaned or "x"


def _is_commit_sha(text: str) -> bool:
    return 7 <= len(text) <= 64 and all(ch in "0123456789abcdef" for ch in text)


def base_ref_for(branch: str) -> str:
    """The ref a worker keeps a project's default branch commit under for conflict resolution."""

    cleaned = branch.strip().lstrip("/")
    if not cleaned:
        raise ValueError("Base branch name cannot be empty.")
    return f"{BASE_REF_PREFIX}{cleaned}"


@dataclass(frozen=True, slots=True)
class MergeTarget:
    """The default branch commit a worker receives to resolve a conflict against."""

    branch: str
    commit: str
    ref: str

    def as_dict(self) -> dict[str, str]:
        return {"branch": self.branch, "commit": self.commit, "ref": self.ref}

    @classmethod
    def from_mapping(cls, data: Any) -> "MergeTarget | None":
        if not isinstance(data, Mapping):
            return None
        branch = str(data.get("branch") or "").strip()
        commit = str(data.get("commit") or "").strip()
        ref = str(data.get("ref") or "").strip()
        if not branch or not commit or not ref:
            return None
        if not _is_commit_sha(commit):
            return None
        if not ref.startswith(BASE_REF_PREFIX) or len(ref) <= len(BASE_REF_PREFIX):
            return None
        return cls(branch=branch, commit=commit, ref=ref)


def repository_of(working_dir: str | Path, *, accepts_commits: bool) -> dict[str, Any] | None:
    """What a worker needs to know to work on this checkout's commit; ``None`` outside git."""

    path = Path(working_dir)
    if not path.is_dir():
        return None
    head = head_sha(path)
    if not head:
        return None
    branch = run_git(path, "branch", "--show-current", check=False).stdout.strip()
    identity = {
        key: run_git(path, "config", f"user.{key}", check=False).stdout.strip()
        for key in ("name", "email")
    }
    mode = MODE_BRANCH if accepts_commits and branch else MODE_COPY
    return {
        "mode": mode,
        "head": head,
        "branch": branch if mode == MODE_BRANCH else None,
        # Commits are made as on the server: the worker's machine may have
        # no git identity, or another person's.
        "identity": {key: value for key, value in identity.items() if value},
    }


def context_files(directory: Path) -> dict[str, str]:
    """The text files of a step's context directory, by path below it.

    The engine writes them into the checkout before a step; they are not
    committed, so they travel beside the bundle.
    """

    files: dict[str, str] = {}
    if not directory.is_dir() or directory.is_symlink():
        return files
    budget = MAX_CONTEXT_BYTES
    for path in sorted(directory.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        budget -= len(text.encode("utf-8"))
        if budget < 0:
            break
        files[path.relative_to(directory).as_posix()] = text
    return files


def known_commits(repo: str | Path, candidates: list[str]) -> list[str]:
    """Those of ``candidates`` that are commits this repository holds."""

    known = []
    for sha in candidates[:MAX_HAVE]:
        text = str(sha).strip()
        if not _is_commit_sha(text):
            continue
        if run_git(repo, "cat-file", "-e", f"{text}^{{commit}}", check=False).returncode == 0:
            known.append(text)
    return known


def write_bundle(
    repo: str | Path,
    head: str,
    dest: Path,
    *,
    name: str,
    have: list[str] | None = None,
    extra: Sequence[str] = (),
) -> bool:
    """Pack ``head`` (and any ``extra`` commits) and their history into ``dest``.

    Returns ``False`` when ``have`` already holds every wanted commit.
    """

    wanted = list(dict.fromkeys([head, *(str(sha).strip() for sha in extra if str(sha).strip())]))
    held = known_commits(repo, list(have or ()))
    held_set = set(held)
    missing = [sha for sha in wanted if sha not in held_set]
    if not missing:
        return False
    part = _ref_part(name)
    refs = [
        f"{OUTGOING_REF_PREFIX}{part}" if index == 0 else f"{OUTGOING_REF_PREFIX}{part}-{index}"
        for index in range(len(missing))
    ]
    for ref, sha in zip(refs, missing):
        run_git(repo, "update-ref", ref, sha)
    try:
        result = run_git(
            repo, "bundle", "create", str(dest), *refs, *(f"^{sha}" for sha in held),
            check=False,
        )  # fmt: skip
    finally:
        for ref in refs:
            run_git(repo, "update-ref", "-d", ref, check=False)
    if result.returncode != 0:
        if "empty bundle" in (result.stderr + result.stdout).lower():
            return False
        raise TransportError(f"The commits could not be packed: {result.stderr or result.stdout}")
    return True


def _bundle_heads(repo: str | Path, bundle: Path) -> list[list[str]]:
    heads = run_git(repo, "bundle", "list-heads", str(bundle), check=False)
    lines = [line.split() for line in heads.stdout.splitlines() if line.strip()]
    if heads.returncode != 0 or not lines or any(len(line) < 2 for line in lines):
        raise TransportError(
            f"This is not a git bundle Foreman can read: {heads.stderr or 'it names no commit'}"
        )
    return lines


def take_bundle(repo: str | Path, bundle: Path, *, name: str) -> str:
    """Read a bundle into ``repo`` under a ref of Foreman's own; the commit it carries.

    The bundle's first head is taken, whatever it is named there.
    """

    lines = _bundle_heads(repo, bundle)
    source = lines[0][1]
    ref = f"{INCOMING_REF_PREFIX}{_ref_part(name)}"
    fetched = run_git(
        repo,
        "-c", "fetch.fsckObjects=true",
        "fetch", "--quiet", "--no-tags",
        str(bundle), f"+{source}:{ref}",
        check=False,
    )  # fmt: skip
    if fetched.returncode != 0:
        raise TransportError(
            "The bundle could not be read (it rests on commits this side does not have, "
            f"or an object in it is damaged): {fetched.stderr or fetched.stdout}"
        )
    sha = head_sha(repo, ref)
    if not sha:
        raise TransportError("The bundle was read but carried no commit.")
    return sha


def take_bundle_heads(repo: str | Path, bundle: Path, *, name: str) -> tuple[list[str], list[str]]:
    """Read every head of ``bundle`` into ``repo`` under temporary incoming refs.

    Returns ``(shas, refs)`` so the caller can pin the commits under durable refs
    and drop the temporary ones.
    """

    lines = _bundle_heads(repo, bundle)
    part = _ref_part(name)
    refs = [f"{INCOMING_REF_PREFIX}{part}-{index}" for index in range(len(lines))]
    refspecs = [f"+{line[1]}:{ref}" for line, ref in zip(lines, refs)]
    fetched = run_git(
        repo,
        "-c", "fetch.fsckObjects=true",
        "fetch", "--quiet", "--no-tags",
        str(bundle), *refspecs,
        check=False,
    )  # fmt: skip
    if fetched.returncode != 0:
        for ref in refs:
            run_git(repo, "update-ref", "-d", ref, check=False)
        raise TransportError(
            "The bundle could not be read (it rests on commits this side does not have, "
            f"or an object in it is damaged): {fetched.stderr or fetched.stdout}"
        )
    shas: list[str] = []
    for ref in refs:
        sha = head_sha(repo, ref)
        if not sha:
            for temp_ref in refs:
                run_git(repo, "update-ref", "-d", temp_ref, check=False)
            raise TransportError("The bundle was read but carried no commit.")
        shas.append(sha)
    return shas, refs


def drop_incoming(repo: str | Path, name: str) -> None:
    run_git(repo, "update-ref", "-d", f"{INCOMING_REF_PREFIX}{_ref_part(name)}", check=False)


@dataclass(frozen=True)
class AppliedCommits:
    before: str
    after: str

    @property
    def moved(self) -> bool:
        return self.before != self.after


def apply_commits(working_dir: str | Path, branch: str, bundle: Path, *, name: str) -> AppliedCommits:
    """Move the task's branch forward to a worker's commits, in the task's own checkout.

    Accepted only when the checkout is on ``branch`` and the bundle's commit
    has the branch's present head in its history: a worker adds to a task's
    branch and never rewrites it. The checkout's files follow, so the
    server's tests and checks read what the worker wrote.
    """

    path = Path(working_dir)
    current = run_git(path, "branch", "--show-current", check=False).stdout.strip()
    if current != branch:
        raise TransportError(
            f"The task's checkout on the server is on {current or 'no branch'}, not {branch}."
        )
    before = head_sha(path)
    if not before:
        raise TransportError("The task's checkout on the server has no commit.")
    after = take_bundle(path, bundle, name=name)
    try:
        if after == before:
            return AppliedCommits(before, after)
        if not is_ancestor(path, before, after):
            raise TransportError(
                f"The worker's commits do not continue the task's branch: {branch} is at "
                f"{before[:12]} on the server, which is not in the history of {after[:12]}. "
                "A worker adds commits to a task's branch and never rewrites it."
            )
        merged = run_git(
            path,
            # No hook of the repository runs for a worker's commits.
            "-c", f"core.hooksPath={os.devnull}",
            "merge", "--ff-only", "--quiet", after,
            check=False,
        )  # fmt: skip
        if merged.returncode != 0:
            raise TransportError(
                "The task's checkout on the server could not be moved to the worker's "
                f"commits: {merged.stderr or merged.stdout}"
            )
        return AppliedCommits(before, after)
    finally:
        drop_incoming(path, name)
