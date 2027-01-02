"""Git helper functions for Foreman workflow execution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Callable

from ..domain.childenv import child_environment, run_clean
from ..domain.errors import ForemanError


class GitError(ForemanError):
    """Raised when a git command needed by Foreman fails."""


@dataclass(slots=True)
class GitCommandResult:
    """Captured output from one git invocation."""

    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str


@dataclass(slots=True)
class GitMergeResult:
    """Result of merging one branch into another."""

    success: bool
    detail: str
    conflict: bool = False
    #: The commit the target branch points at after a successful merge.
    sha: str | None = None
    #: The commit of the branch that was merged (or attempted) into the target.
    source_sha: str | None = None
    #: The merge was undone because ``finish`` refused it; ``detail`` says why.
    refused: bool = False


def run_git(repo_path: str | Path, *args: str, check: bool = True) -> GitCommandResult:
    """Run one git command in the target repository.

    A hook it starts carries the mark of an agent's step (``run_clean`` says why).
    """

    result = run_clean(
        ["git", *args],
        cwd=Path(repo_path),
        capture_output=True,
        text=True,
        check=False,
    )
    command_result = GitCommandResult(
        args=tuple(args),
        returncode=result.returncode,
        stdout=result.stdout.strip(),
        stderr=result.stderr.strip(),
    )
    if check and result.returncode != 0:
        detail = command_result.stderr or command_result.stdout or "git command failed"
        raise GitError(f"git {' '.join(args)} failed in {repo_path}: {detail}")
    return command_result


def head_sha(repo_path: str | Path, ref: str = "HEAD") -> str | None:
    """Return the SHA of a given ref, or None if the ref does not exist."""
    result = run_git(repo_path, "rev-parse", ref, check=False)
    return result.stdout if result.returncode == 0 else None


def branch_exists(repo_path: str | Path, branch_name: str) -> bool:
    """Return whether the repository already has a local branch."""

    result = run_git(
        repo_path,
        "show-ref",
        "--verify",
        "--quiet",
        f"refs/heads/{branch_name}",
        check=False,
    )
    return result.returncode == 0


def checkout_branch(
    repo_path: str | Path,
    branch_name: str,
    *,
    create: bool = False,
    base_branch: str | None = None,
) -> None:
    """Check out one branch, optionally creating it from a base branch.

    Checking out the branch that is already checked out is a no-op. That is
    not just an optimisation: ``git checkout <current-branch>`` fails while
    the index holds unresolved conflicts ("you need to resolve your current
    index first"), and a develop pass resuming after an interrupted merge
    must be able to reach that tree exactly as it was left.
    """

    if worktree_branch(repo_path) == branch_name:
        return

    if create:
        if branch_exists(repo_path, branch_name):
            run_git(repo_path, "checkout", branch_name)
            return
        if base_branch is not None:
            run_git(repo_path, "checkout", base_branch)
        run_git(repo_path, "checkout", "-b", branch_name)
        return

    if not branch_exists(repo_path, branch_name):
        raise GitError(f"Branch {branch_name!r} does not exist in {repo_path}.")
    run_git(repo_path, "checkout", branch_name)


def current_branch(repo_path: str | Path) -> str:
    """Return the currently checked out branch name."""
    result = run_git(repo_path, "branch", "--show-current")
    return result.stdout


def worktree_branch(repo_path: str | Path) -> str | None:
    """Return the branch checked out in the worktree, or None if detached HEAD."""
    try:
        return current_branch(repo_path) or None
    except GitError:
        return None


def is_worktree_clean(repo_path: str | Path) -> bool:
    """Return whether the repository has no staged or unstaged file changes."""

    result = run_git(repo_path, "status", "--porcelain")
    return result.stdout == ""


def commits_on_no_branch(tree: str | Path) -> tuple[str, ...]:
    """The commits only the HEAD of the worktree ``tree`` holds, newest first: ``<short sha> <subject>``.

    Made with HEAD detached, they are on no local branch, and go with the
    tree. A remote's branch or a tag does not count. Raises ``GitError`` when
    git cannot say.
    """

    if head_sha(tree) is None:
        # A branch with no commit yet, or one deleted under the tree: HEAD holds nothing.
        run_git(tree, "symbolic-ref", "-q", "HEAD")
        return ()
    found = run_git(
        tree, "log", "--no-show-signature", "--no-color", "--format=%h %s", "HEAD", "--not", "--branches"
    )
    return tuple(found.stdout.splitlines())


def work_not_in_ref(repo_path: str | Path, tree: str | Path, ref: str) -> tuple[str, ...]:
    """The files in the folder ``tree`` that the commit ``ref`` does not hold as they are.

    For a folder that was a checkout and has lost its ``.git`` file: git run
    inside it fails, or answers for the repository around it. The folder is
    read against ``ref`` through an index of its own, so nothing in the
    repository or in the folder is written. A file changed or added is listed;
    one that is missing is not (``ref`` has it), nor is an ignored one, by
    ``ref``'s own ``.gitignore`` where the folder's is missing. Raises
    ``GitError`` when git cannot say.
    """

    tree = Path(tree).resolve()
    git_dir = run_git(repo_path, "rev-parse", "--absolute-git-dir").stdout
    with tempfile.TemporaryDirectory(prefix="foreman-index-") as temp_dir:
        env = child_environment()
        env["GIT_INDEX_FILE"] = str(Path(temp_dir) / "index")

        def run(*args: str, check: bool = True) -> list[str]:
            result = run_clean(
                ["git", f"--git-dir={git_dir}", f"--work-tree={tree}", *args],
                cwd=tree,
                env=env,
                capture_output=True,
                check=False,
            )
            if check and result.returncode != 0:
                detail = _decode(result.stderr).strip() or "git command failed"
                raise GitError(f"git could not compare {tree} with {ref}: {detail}")
            return [os.fsdecode(name) for name in result.stdout.split(b"\0") if name]

        run("read-tree", ref)
        # git reads a missing .gitignore from the index only when the entry is
        # marked skip-worktree; without the mark, what it ignores would read as
        # work (a virtualenv, a build folder).
        missing = [
            name
            for name in run("ls-files", "-z", "--", ":(glob)**/.gitignore")
            if not os.path.lexists(tree / name)
        ]
        if missing:
            run("update-index", "--skip-worktree", "--", *missing)
        # The exit status only says that some file differs.
        run("update-index", "-q", "--refresh", check=False)
        changed = run("diff-files", "-z", "--name-only", "--diff-filter=d")
        added = run("ls-files", "-z", "--others", "--exclude-standard")
    return tuple(sorted({*changed, *added}))


def _status_entries(repo_path: str | Path) -> list[tuple[str, str]]:
    """The ``git status`` entries of a worktree: each path with its two status letters."""

    code, raw = git_bytes(
        repo_path, ["status", "--porcelain", "-z", "--untracked-files=all", "--ignored=no"]
    )
    if code != 0:
        raise GitError(f"git could not list the uncommitted files in {repo_path}")
    tokens = _decode(raw).split("\0")
    entries: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        entries.setdefault(entry[3:], entry[:2])
        if entry[0] in ("R", "C") or entry[1] in ("R", "C"):
            if i < len(tokens) and tokens[i]:
                entries.setdefault(tokens[i], entry[:2])
            i += 1
    return list(entries.items())


def uncommitted_paths(repo_path: str | Path) -> list[str]:
    """Return the paths with staged, unstaged or untracked changes in a worktree.

    Untracked files count (each one, not just its directory); ignored files do
    not. A rename lists both paths. Raises ``GitError`` when git cannot say.
    """

    return [path for path, _ in _status_entries(repo_path)]


#: What a snapshot records for a path git does not read as one file: a
#: submodule or a nested repository. Its files are not hashed one by one, so
#: the write-scope check names it as one it cannot check; the record carries a
#: digest of its state after a colon (its head and its own uncommitted files),
#: so a nested repository that was already dirty when a step began is still
#: blamed when the step changes it again.
NESTED_REPOSITORY = "nested-repository"

#: Upper bounds on full-content hashing of untracked/loose files inside one
#: nested repository before falling back to stat metadata (FOR-154).
_NESTED_MAX_HASHED_FILES = 200
_NESTED_MAX_HASHED_BYTES = 8 * 1024 * 1024


def _nested_entry_digest(
    root: Path,
    name: str,
    code: str,
    staged: dict[str, str],
    remaining_files: int,
    remaining_bytes: int,
) -> tuple[str, int, int, bool]:
    target = root / name
    used_bound = False
    try:
        if target.is_symlink():
            text = hashlib.sha256(
                os.readlink(target).encode("utf-8", "surrogateescape")
            ).hexdigest()
        elif target.is_dir() and (target / ".git").exists() or name.endswith("/"):
            sub_head = run_git(target, "rev-parse", "--verify", "-q", "HEAD", check=False)
            text = (
                f"{NESTED_REPOSITORY}:{sub_head.stdout.strip()}"
                if sub_head.returncode == 0
                else f"{NESTED_REPOSITORY}:no-head"
            )
        elif target.is_file():
            st = target.stat()
            if remaining_files > 0 and st.st_size <= remaining_bytes:
                text = _hash_file(target)
                remaining_files -= 1
                remaining_bytes -= st.st_size
            else:
                text = f"stat:{st.st_size}:{st.st_mtime_ns}"
                used_bound = True
        else:
            text = "gone"
    except OSError:
        text = "unreadable"
    if code[0] not in " ?" and code[1] != " " and name in staged:
        text = f"{text}+staged:{staged[name]}"
    return text, remaining_files, remaining_bytes, used_bound


def _nested_state(path: Path) -> str:
    """``NESTED_REPOSITORY`` with a digest of a nested repository's head and loose files.

    What cannot be read is part of the digest as such (``unreadable``), never a
    reason to fail the snapshot. On large untracked trees, full content hashing
    stops after ``_NESTED_MAX_HASHED_FILES`` files or ``_NESTED_MAX_HASHED_BYTES``
    bytes and hashes file size + mtime metadata for the rest so snapshots stay
    bounded.
    """

    digest = hashlib.sha256()
    head = run_git(path, "rev-parse", "--verify", "-q", "HEAD", check=False)
    digest.update(head.stdout.strip().encode() if head.returncode == 0 else b"no-head")
    try:
        entries = sorted(_status_entries(path), key=lambda item: item[0])
        staged = _index_blobs(path) if any(code[0] not in " ?" for _, code in entries) else {}
    except (GitError, OSError):
        digest.update(b"\0unreadable")
    else:
        remaining_files = _NESTED_MAX_HASHED_FILES
        remaining_bytes = _NESTED_MAX_HASHED_BYTES
        bounded = False
        for name, code in entries:
            text, remaining_files, remaining_bytes, entry_bounded = _nested_entry_digest(
                path, name, code, staged, remaining_files, remaining_bytes
            )
            bounded = bounded or entry_bounded
            digest.update(f"\0{name}\0{text}".encode("utf-8", "surrogateescape"))
        if bounded:
            digest.update(b"\0bounded")
    return f"{NESTED_REPOSITORY}:{digest.hexdigest()}"


def is_nested_repository(digest: str | None) -> bool:
    """Whether a snapshot's record is a nested repository's (in either form it was kept in)."""

    return bool(digest) and (digest == NESTED_REPOSITORY or digest.startswith(f"{NESTED_REPOSITORY}:"))

#: How much of a file is read at a time when hashing it.
_HASH_CHUNK = 1024 * 1024


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _index_blobs(repo_path: str | Path) -> dict[str, str]:
    """The object each staged path has in the index (stage 0)."""

    code, raw = git_bytes(repo_path, ["ls-files", "-s", "-z"])
    if code != 0:
        raise GitError(f"git could not read the index of {repo_path}")
    blobs: dict[str, str] = {}
    for entry in _decode(raw).split("\0"):
        meta, _, name = entry.partition("\t")
        fields = meta.split()
        if len(fields) == 3 and fields[2] == "0":
            blobs[name] = fields[1]
    return blobs


def uncommitted_snapshot(repo_path: str | Path) -> dict[str, str]:
    """The uncommitted paths of a worktree, each with a hash of its content now.

    A file that is gone (a deletion) hashes as ``gone``; a symlink hashes what
    it points at; a submodule or nested repository is recorded as
    ``NESTED_REPOSITORY`` with a digest of its head and loose files (see
    ``_nested_state``). A path whose staged content differs from its worktree
    content also carries the staged content (``<worktree hash>+staged:<object>``),
    so staging a different version of a file whose worktree content is the same
    is a change too; staging a file as it is (the index then equals the
    worktree) changes nothing, and is not. Two snapshots tell which paths a step left or changed: a
    path in the later one that is missing from the earlier one, or whose hash
    differs. Raises ``GitError`` when git cannot say.
    """

    root = Path(repo_path)
    entries = _status_entries(root)
    staged = _index_blobs(root) if any(code[0] not in " ?" for _, code in entries) else {}
    snapshot: dict[str, str] = {}
    for path, code in entries:
        target = root / path
        try:
            if target.is_symlink():
                text = hashlib.sha256(
                    os.readlink(target).encode("utf-8", "surrogateescape")
                ).hexdigest()
            elif target.is_file():
                text = _hash_file(target)
            elif target.is_dir() and (target / ".git").exists() or path.endswith("/"):
                snapshot[path] = _nested_state(target)
                continue
            else:
                text = "gone"
        except OSError:
            text = "unreadable"
        if code[0] not in " ?" and code[1] != " " and path in staged:
            # Staged, and the worktree differs from what is staged: the staged
            # version is a content of its own. When the worktree equals the
            # index (the second letter is blank) the worktree's hash says it.
            text = f"{text}+staged:{staged[path]}"
        snapshot[path] = text
    return snapshot


#: How long a push may take before it is given up on.
PUSH_TIMEOUT_SECONDS = 120


def push_branch(
    repo_path: str | Path,
    *,
    remote: str,
    branch: str,
    timeout: float = PUSH_TIMEOUT_SECONDS,
) -> GitCommandResult:
    """Push one branch to a remote. Never raises; the result says what happened.

    Git is told not to ask for credentials: nobody is there to answer, and a
    prompt would hold the step open until the timeout.
    """

    return _push(repo_path, remote, f"refs/heads/{branch}:refs/heads/{branch}", timeout)


def push_tag(
    repo_path: str | Path,
    *,
    remote: str,
    tag: str,
    timeout: float = PUSH_TIMEOUT_SECONDS,
) -> GitCommandResult:
    """Push one tag to a remote. Never raises; the result says what happened."""

    return _push(repo_path, remote, f"refs/tags/{tag}:refs/tags/{tag}", timeout)


def _push(repo_path: str | Path, remote: str, refspec: str, timeout: float) -> GitCommandResult:
    args = ("push", remote, refspec)
    try:
        result = run_clean(
            ["git", *args],
            cwd=Path(repo_path),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired:
        return GitCommandResult(
            args=args, returncode=124, stdout="", stderr=f"git push timed out after {timeout:.0f}s"
        )
    except OSError as exc:
        return GitCommandResult(args=args, returncode=1, stdout="", stderr=str(exc))
    return GitCommandResult(
        args=args,
        returncode=result.returncode,
        stdout=result.stdout.strip(),
        stderr=result.stderr.strip(),
    )


def tag_commit(repo_path: str | Path, tag: str) -> str | None:
    """The commit a tag points at, or None when there is no such tag."""

    result = run_git(repo_path, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}", check=False)
    sha = result.stdout.strip()
    return sha if result.returncode == 0 and sha else None


def create_tag(repo_path: str | Path, tag: str, sha: str, message: str) -> GitCommandResult:
    """Create an annotated tag at ``sha``. Never raises; the result says what happened."""

    return run_git(repo_path, "tag", "--annotate", tag, "--message", message, sha, check=False)


def merge_branch(
    repo_path: str | Path,
    source_branch: str,
    target_branch: str,
    *,
    finish: Callable[[Path], str | None] | None = None,
    message: str | None = None,
) -> GitMergeResult:
    """Merge one source branch into the target branch.

    ``message`` is the merge commit's message; git's own when it is None.

    With ``finish``, the merge is made without its commit and ``finish`` is
    called on the tree: it may change and stage files, which then land in the
    merge commit, or return a reason to refuse, which undoes the merge.
    """

    checkout_branch(repo_path, target_branch)
    result = run_git(
        repo_path,
        "merge",
        "--no-ff",
        *(("--no-commit",) if finish else ()),
        *(("--message", message) if message else ()),
        "--no-edit",
        source_branch,
        check=False,
    )
    if result.returncode == 0:
        if finish and merge_in_progress(repo_path):
            try:
                refusal = finish(Path(repo_path))
            except Exception as exc:  # noqa: BLE001 - the tree must never be left mid-merge
                # A merge left half made would refuse every merge after it.
                run_git(repo_path, "reset", "--hard", "HEAD", check=False)
                return GitMergeResult(
                    success=False,
                    detail=f"The merge was undone: finishing it failed ({type(exc).__name__}: {exc}).",
                )
            if refusal is not None:
                run_git(repo_path, "reset", "--hard", "HEAD", check=False)
                return GitMergeResult(success=False, detail=refusal, refused=True)
            # A plain merge runs no pre-commit hook; this commit is that merge's.
            committed = run_git(repo_path, "commit", "--no-edit", "--no-verify", check=False)
            if committed.returncode != 0:
                run_git(repo_path, "reset", "--hard", "HEAD", check=False)
                detail = committed.stderr or committed.stdout or "git commit failed"
                return GitMergeResult(success=False, detail=detail)
        detail = result.stdout or f"Merged {source_branch} into {target_branch}."
        head = run_git(repo_path, "rev-parse", "HEAD", check=False)
        sha = head.stdout.strip() if head.returncode == 0 else ""
        return GitMergeResult(success=True, detail=detail, sha=sha or None)

    run_git(repo_path, "merge", "--abort", check=False)
    detail = result.stderr or result.stdout or "git merge failed"
    return GitMergeResult(
        success=False,
        detail=detail,
        conflict=_looks_like_merge_conflict(detail),
    )


def merge_in_progress(repo_path: str | Path) -> bool:
    """Return whether the worktree has an unconcluded merge (``MERGE_HEAD`` exists)."""

    result = run_git(repo_path, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
    return result.returncode == 0


#: How far back the branch's first-parent history is searched for the commit
#: a checkout still shows. A checkout further behind than this is left alone.
FOLLOW_SEARCH_DEPTH = 1000


@dataclass(frozen=True, slots=True)
class CheckoutFollow:
    """What :func:`follow_branch_in_checkout` did to one checkout.

    ``state`` is ``other_branch`` (the checkout is not on the branch; nothing
    to do), ``current`` (its files already show the branch's head),
    ``updated`` (its files were brought from ``from_sha`` to the head) or
    ``left`` (they were not, for ``reason``).
    """

    state: str
    from_sha: str | None = None
    reason: str = ""


def follow_branch_in_checkout(repo_path: str | Path, branch: str, sha: str) -> CheckoutFollow:
    """Bring a checkout that has ``branch`` checked out up to ``sha`` (ADR-0031).

    A merge in another worktree moves the branch under a checkout sitting on
    it: its files go on describing the commit before, and git reports the
    merged work as staged deletions. This does what a fast-forward pull would
    have done there. The commit the checkout shows is found by its index: the
    index must equal the tree of a commit in the branch's first-parent
    history, so anything staged that was never committed makes it ``left``.
    ``git read-tree -m -u`` then moves index and files from that commit to
    ``sha``; it keeps a person's untracked files and unstaged edits and
    refuses, changing nothing, where the update would overwrite one.
    """

    if worktree_branch(repo_path) != branch:
        return CheckoutFollow("other_branch")
    if merge_in_progress(repo_path):
        return CheckoutFollow("left", reason="a merge is in progress there")
    index_tree = run_git(repo_path, "write-tree", check=False)
    if index_tree.returncode != 0:
        return CheckoutFollow("left", reason="its index has unresolved conflicts")
    target_tree = run_git(repo_path, "rev-parse", f"{sha}^{{tree}}", check=False)
    if target_tree.returncode != 0:
        return CheckoutFollow("left", reason=f"commit {sha} is not in that repository")
    if index_tree.stdout == target_tree.stdout:
        return CheckoutFollow("current")
    history = run_git(
        repo_path,
        "log",
        "--first-parent",
        f"-n{FOLLOW_SEARCH_DEPTH}",
        "--format=%H %T",
        sha,
        check=False,
    )
    shown = next(
        (
            commit
            for commit, _, tree in (line.partition(" ") for line in history.stdout.splitlines())
            if tree == index_tree.stdout
        ),
        None,
    )
    if shown is None:
        return CheckoutFollow(
            "left",
            reason=f"it holds staged changes that are not a commit of {branch}",
        )
    moved = run_git(repo_path, "read-tree", "-m", "-u", shown, sha, check=False)
    if moved.returncode != 0:
        detail = moved.stderr or moved.stdout or "git read-tree failed"
        return CheckoutFollow("left", from_sha=shown, reason=detail)
    return CheckoutFollow("updated", from_sha=shown)


def commits_behind(repo_path: str | Path, branch_name: str, base_branch: str) -> int:
    """Return how many commits ``base_branch`` has that ``branch_name`` lacks.

    Zero means the branch already contains the base branch's history, so a
    merge from the base would be a no-op.
    """

    result = run_git(
        repo_path,
        "rev-list",
        "--count",
        f"{branch_name}..{base_branch}",
        check=False,
    )
    if result.returncode != 0:
        return 0
    try:
        return int(result.stdout.strip() or "0")
    except ValueError:
        return 0


def sync_branch_with_base(
    repo_path: str | Path,
    branch_name: str,
    base_branch: str,
) -> GitMergeResult:
    """Merge the current base branch into an existing task branch.

    Foreman uses this during merge-conflict recovery so a stale task branch can
    be refreshed against the latest default branch before the developer tries to
    resolve the conflict and return for another review cycle.
    """

    checkout_branch(repo_path, branch_name)
    base_sha = head_sha(repo_path, f"refs/heads/{base_branch}") or head_sha(repo_path, base_branch)
    result = run_git(
        repo_path,
        "merge",
        "--no-ff",
        "--no-edit",
        base_branch,
        check=False,
    )
    if result.returncode == 0:
        detail = result.stdout or f"Merged {base_branch} into {branch_name}."
        return GitMergeResult(success=True, detail=detail, source_sha=base_sha)

    # Read MERGE_HEAD before aborting so the caller gets the exact commit git tried to merge.
    merge_head = head_sha(repo_path, "MERGE_HEAD")
    run_git(repo_path, "merge", "--abort", check=False)
    detail = result.stderr or result.stdout or "git merge failed"
    return GitMergeResult(
        success=False,
        detail=detail,
        conflict=_looks_like_merge_conflict(detail),
        source_sha=merge_head or base_sha,
    )


def status_text(repo_path: str | Path) -> str:
    """Return a compact git status string for prompt context."""

    result = run_git(repo_path, "status", "--short", "--branch")
    return result.stdout


def changed_files(
    repo_path: str | Path,
    *,
    target_branch: str,
    branch_name: str | None,
) -> str:
    """Return changed file names for one branch compared to the target branch."""

    if not branch_name:
        return ""
    result = run_git(
        repo_path,
        "diff",
        "--name-only",
        f"{target_branch}...{branch_name}",
        check=False,
    )
    if result.returncode != 0:
        return ""
    return result.stdout


def recent_commits(
    repo_path: str | Path,
    *,
    branch_name: str | None,
    limit: int = 5,
) -> str:
    """Return recent commit subjects for one branch."""

    ref = branch_name or "HEAD"
    result = run_git(
        repo_path,
        "log",
        "--oneline",
        f"-n{limit}",
        ref,
        check=False,
    )
    if result.returncode != 0:
        return ""
    return result.stdout


@dataclass(frozen=True, slots=True)
class FileChange:
    """One file a branch changes against its base.

    ``status`` is ``added``, ``modified``, ``deleted`` or ``renamed``;
    ``old_path`` is set only for a rename. A binary file has no line counts, so
    ``added`` and ``deleted`` are zero and ``binary`` is true.
    """

    path: str
    status: str
    added: int = 0
    deleted: int = 0
    binary: bool = False
    old_path: str | None = None


_STATUS_NAMES = {"A": "added", "M": "modified", "D": "deleted", "R": "renamed", "C": "added", "T": "modified"}


def git_bytes(repo_path: str | Path, args: list[str]) -> tuple[int, bytes]:
    """Run git with a fixed argument list and return the exit code and raw stdout.

    Nothing goes through a shell, and the output is not stripped, so NUL
    separated records and diff text keep their exact bytes.
    """

    result = run_clean(
        ["git", *args],
        cwd=Path(repo_path),
        capture_output=True,
        check=False,
    )
    return result.returncode, result.stdout


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def merge_base(repo_path: str | Path, base_branch: str, branch_name: str) -> str | None:
    """Return the commit where ``branch_name`` left ``base_branch``, if any."""

    result = run_git(repo_path, "merge-base", base_branch, branch_name, check=False)
    return result.stdout if result.returncode == 0 and result.stdout else None


def merge_bases(repo_path: str | Path, base_branch: str, ref: str) -> list[str]:
    """Every best common ancestor of ``base_branch`` and ``ref`` (``merge-base --all``).

    Empty when they share no history. Two histories merged into each other
    both ways (a criss-cross) have several. Raises ``GitError`` when git
    cannot say (an unknown ref, a failing repository).
    """

    result = run_git(repo_path, "merge-base", "--all", base_branch, ref, check=False)
    if result.returncode == 1 and not result.stdout:
        return []
    if result.returncode != 0:
        raise GitError(f"git could not find where {ref[:12]} left {base_branch} in {repo_path}")
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def landed_as(repo_path: str | Path, head: str, base_branch: str) -> str | None:
    """Return the commit on ``base_branch`` that brought ``head`` in, if any.

    That is the oldest commit on the base branch's first-parent line that
    contains ``head``: the merge commit of a ``--no-ff`` merge. ``None`` when
    ``head`` is not in the base branch, or is itself on its first-parent line
    (a fast-forward, where no one commit holds the change).
    """

    if run_git(repo_path, "merge-base", "--is-ancestor", head, base_branch, check=False).returncode != 0:
        return None
    result = run_git(
        repo_path, "rev-list", "--first-parent", "--ancestry-path", f"{head}..{base_branch}", check=False
    )
    if result.returncode != 0 or not result.stdout:
        return None
    landed = result.stdout.splitlines()[-1].strip()
    parents = run_git(repo_path, "rev-list", "--parents", "-n", "1", landed, check=False)
    if parents.returncode != 0 or len(parents.stdout.split()) < 3:
        return None
    return landed


def commits_ahead(repo_path: str | Path, branch_name: str, base_branch: str) -> int:
    """Return how many commits ``branch_name`` has that ``base_branch`` lacks."""

    return commits_behind(repo_path, base_branch, branch_name)


def commits_made_since(repo_path: str | Path, ref: str, before: str | None, base_branch: str) -> int:
    """How many commits of its own ``ref`` has that ``before`` had not.

    Of its own: not ``base_branch``'s, and not the merges that bring a branch
    up to date with it.
    """

    left = [f"^{base_branch}"] + ([f"^{before}"] if before else [])
    return int(run_git(repo_path, "rev-list", "--count", "--no-merges", ref, *left).stdout.strip() or "0")


def branch_changes(
    repo_path: str | Path,
    *,
    base_branch: str,
    branch_name: str,
) -> list[FileChange]:
    """Return the files ``branch_name`` changes since it left ``base_branch``.

    This is the comparison a merge would land (``base...branch``). It combines
    ``--numstat`` (line counts, as completion evidence reads them) with
    ``--name-status`` (the kind of change), both in ``-z`` form so a path with
    spaces or a newline is exact. Raises ``GitError`` when git cannot compare.
    """

    return _diff_changes(repo_path, [f"{base_branch}...{branch_name}"])


def commit_changes(repo_path: str | Path, from_sha: str, to_sha: str) -> list[FileChange]:
    """Return the files that differ between two commits, ``from_sha`` to ``to_sha``.

    The comparison is of the two trees (not a merge base), so it is what a
    step did to the branch between the two heads. Raises ``GitError`` when git
    cannot compare.
    """

    return _diff_changes(repo_path, [from_sha, to_sha])


_HUNK_HEADER_RE = re.compile(rb"^@@ [^@]+ @@(.*)$")


def _normalize_zero_context_patch(patch: bytes) -> bytes:
    """Drop blob index hashes and line numbers from a ``--unified=0`` patch.

    When the default branch edits another part of a file that a waived branch
    also touched and merges cleanly, line numbers and base blob hashes shift
    while the hunks added or removed by the branch do not.
    """

    lines: list[bytes] = []
    for line in patch.splitlines():
        if line.startswith(b"index "):
            continue
        match = _HUNK_HEADER_RE.match(line)
        if match:
            lines.append(b"@@" + match.group(1))
        else:
            lines.append(line)
    return b"\n".join(lines)


def same_branch_diff(
    repo_path: str | Path,
    *,
    waiver_base: str,
    waiver_head: str,
    current_base: str,
    current_head: str,
) -> bool:
    """Return whether ``current_head`` introduces the same diff over ``current_base``
    as ``waiver_head`` introduced over ``waiver_base``.

    Used to keep a merge waiver valid when the default branch moves and is
    merged into (or rebased under) the task branch without changing the branch's
    own diff. Fails closed (returns ``False``) on any git or OS error.
    """

    try:
        waived_mb = merge_base(repo_path, waiver_base, waiver_head)
        current_mb = merge_base(repo_path, current_base, current_head)
        if not waived_mb or not current_mb:
            return False

        w_code, w_names = git_bytes(
            repo_path, ["diff", "--name-only", "-z", waived_mb, waiver_head]
        )
        c_code, c_names = git_bytes(
            repo_path, ["diff", "--name-only", "-z", current_mb, current_head]
        )
        if w_code != 0 or c_code != 0:
            return False

        w_paths = sorted(p for p in w_names.split(b"\0") if p)
        c_paths = sorted(p for p in c_names.split(b"\0") if p)
        if w_paths != c_paths:
            return False
        if not w_paths:
            return True

        for raw_path in w_paths:
            path = raw_path.decode("utf-8", errors="surrogateescape")
            same_base_blob = tree_entry_at(repo_path, waived_mb, path) == tree_entry_at(
                repo_path, current_mb, path
            )
            diff_args = ["diff", "--binary", "--no-ext-diff", "--no-color"]
            if not same_base_blob:
                diff_args.append("--unified=0")
            w_pcode, w_patch = git_bytes(
                repo_path, [*diff_args, waived_mb, waiver_head, "--", path]
            )
            c_pcode, c_patch = git_bytes(
                repo_path, [*diff_args, current_mb, current_head, "--", path]
            )
            if w_pcode != 0 or c_pcode != 0:
                return False
            if same_base_blob:
                if w_patch != c_patch:
                    return False
            elif _normalize_zero_context_patch(w_patch) != _normalize_zero_context_patch(
                c_patch
            ):
                return False
        return True
    except (GitError, OSError):
        return False


def own_commit_changes(
    repo_path: str | Path,
    *,
    before: str | None,
    after: str,
    default_branch: str,
    edited_merges_only: bool = False,
) -> list[FileChange]:
    """Return the files the commits from ``before`` to ``after`` changed, in order.

    Only a step's own work counts. A commit the default branch already has
    does not (what a branch refresh or an agent's merge of the default branch
    brought in, fast-forwarded or not). A merge commit counts only its own
    changes: the paths whose result differs from every parent, so a clean
    merge adds nothing while a conflict resolution or an edit made inside the
    merge does. A rename or copy counts both its paths (``path`` and
    ``old_path``). A path several commits touch is listed once, at its first
    position, with its last status. ``before`` is the branch head when the
    step began; ``None`` for a branch that did not exist then (everything on
    it that the default branch lacks). The default branch is resolved as
    ``refs/heads/<name>``. Raises ``GitError`` when git cannot list them.

    ``edited_merges_only`` narrows what a merge counts: a file counts only
    where the merge has a hunk that no parent has (a conflict resolution or an
    edit), not when its result merely differs from each parent at file level,
    as a file both the branch and the default branch edited in different
    places does. A freeze uses it (ADR-0041 section 3).
    """

    spec = [f"{before}..{after}"] if before else [after]
    listed = run_git(
        repo_path,
        "rev-list",
        "--reverse",
        "--parents",
        *spec,
        f"^refs/heads/{default_branch}",
        "--",
    )
    changes: dict[str, FileChange] = {}
    # Every path a rename left, kept even when a later commit touches the
    # destination again (the dict below keeps one change per path).
    sources: dict[str, None] = {}
    for line in listed.stdout.splitlines():
        shas = line.split()
        if not shas:
            continue
        sha, merge = shas[0], len(shas) > 2
        if merge:
            code, raw = git_bytes(
                repo_path, ["diff-tree", "-r", "--cc", "--name-status", "-z", "--no-commit-id", sha]
            )
            if code != 0:
                raise GitError(f"git could not list the paths merge {sha} changed in {repo_path}")
            found = _parse_name_status(_decode(raw), {})
            if edited_merges_only:
                found = _with_combined_hunks(repo_path, sha, found)
            else:
                found = _with_dropped_default_changes(
                    repo_path, sha, shas[1:], default_branch, found
                )
            found = _without_clean_renames(repo_path, sha, shas[1:], found)
        else:
            found = _diff_changes(
                repo_path, [sha], tree_command=["diff-tree", "--root", "--no-commit-id"]
            )
        for change in found:
            if change.old_path:
                sources.setdefault(change.old_path, None)
            # A dict keeps the first position and takes the last status.
            changes[change.path] = change
    for source in sources:
        if source not in changes:
            changes[source] = FileChange(path=source, status="deleted")
    return list(changes.values())


def _diff_names(repo_path: str | Path, left: str, right: str) -> set[str]:
    """The paths whose content differs between two commits (renames are not followed)."""

    code, raw = git_bytes(
        repo_path, ["diff", "--name-only", "-z", "--no-renames", left, right, "--"]
    )
    if code != 0:
        raise GitError(f"git could not compare {left} and {right} in {repo_path}")
    return {path for path in _decode(raw).split("\0") if path}


def _blob_bytes(repo_path: str | Path, revision: str, path: str) -> bytes | None:
    """One file as a commit has it, or None when the commit has no such file."""

    code, raw = git_bytes(repo_path, ["cat-file", "blob", f"{revision}:{path}"])
    return raw if code == 0 else None


def _with_dropped_default_changes(
    repo_path: str | Path,
    sha: str,
    parents: list[str],
    default_branch: str,
    found: list[FileChange],
) -> list[FileChange]:
    """Add the paths a merge of the default branch left without the default branch's change.

    A merge that keeps none of the default branch's change to a path (``-s
    ours``, a conflict resolved to the branch's side) lists nothing for it
    under ``--cc``, yet merging the branch back would revert that change. For
    each other parent that the default branch has, a path the default branch
    changed since the merge base, and whose result is not the default
    branch's, counts as a change of the merge when its result differs from git's
    clean three-way merge of that file (first parent, merge base, other
    parent); or, when that merge conflicts, when the result is the first
    parent's. A branch that already held the default branch's change keeps its
    file in a clean merge, which reverts nothing and is not blamed.
    """

    if len(parents) < 2:
        return found
    first = parents[0]
    known = {change.path for change in found}
    added: list[FileChange] = []
    for other in parents[1:]:
        if not is_ancestor(repo_path, other, f"refs/heads/{default_branch}"):
            continue
        base = run_git(repo_path, "merge-base", first, other, check=False)
        if base.returncode != 0 or not base.stdout.strip():
            continue
        base_sha = base.stdout.strip()
        changed_by_default = _diff_names(repo_path, base_sha, other)
        differs_from_other = _diff_names(repo_path, sha, other)
        for path in sorted(changed_by_default & differs_from_other):
            if path in known:
                continue
            result = _blob_bytes(repo_path, sha, path)
            ours = _blob_bytes(repo_path, first, path)
            merged = merge_file_bytes(
                ours or b"",
                _blob_bytes(repo_path, base_sha, path) or b"",
                _blob_bytes(repo_path, other, path) or b"",
            )
            if merged is None:
                dropped = result == ours
            else:
                dropped = result != merged
            if dropped:
                known.add(path)
                added.append(FileChange(path=path, status="modified"))
    return [*found, *added]


def _without_clean_renames(
    repo_path: str | Path,
    sha: str,
    parents: list[str],
    found: list[FileChange],
) -> list[FileChange]:
    """Drop the paths a two-parent merge took cleanly across a rename.

    ``--cc`` does not follow renames: when one side renamed a file the other
    edited, the merge's new path differs from both parents by path, so it is
    listed though the merge only combined the two. With rename detection
    (``-M --combined-all-paths``) each parent's own path for it is known; the
    path is dropped when the merge's file is exactly git's clean three-way
    merge of the parents' files over the merge base's (the base read at either
    parent's path). A conflict, or a result that is not the clean merge (an
    edit, or one side's change left out), keeps it.
    """

    if len(parents) != 2 or not found:
        return found
    code, raw = git_bytes(
        repo_path,
        [
            "diff-tree", "-r", "--cc", "-M", "--combined-all-paths",
            "--name-status", "-z", "--no-commit-id", sha,
        ],
    )
    if code != 0:
        raise GitError(f"git could not list the renames merge {sha} took in {repo_path}")
    tokens = _decode(raw).split("\0")
    renamed: dict[str, tuple[str, str]] = {}
    i = 0
    while i < len(tokens):
        letters = tokens[i]
        i += 1
        if not letters:
            continue
        paths = tokens[i:i + len(parents) + 1]
        i += len(parents) + 1
        if len(paths) != len(parents) + 1:
            break
        if "R" in letters and len(set(paths)) > 1:
            renamed[paths[-1]] = (paths[0], paths[1])
    if not renamed:
        return found
    base = run_git(repo_path, "merge-base", parents[0], parents[1], check=False)
    if base.returncode != 0 or not base.stdout.strip():
        return found
    base_sha = base.stdout.strip()
    clean: set[str] = set()
    for path, (first_path, other_path) in renamed.items():
        result = _blob_bytes(repo_path, sha, path)
        if result is None:
            continue
        base_blob = _blob_bytes(repo_path, base_sha, first_path)
        if base_blob is None:
            base_blob = _blob_bytes(repo_path, base_sha, other_path)
        ours = _blob_bytes(repo_path, parents[0], first_path)
        theirs = _blob_bytes(repo_path, parents[1], other_path)
        if base_blob is None or ours is None or theirs is None:
            continue
        if merge_file_bytes(ours, base_blob, theirs) == result and _same_mode(
            repo_path, sha, path, parents, (first_path, other_path)
        ):
            clean.add(path)
    return [change for change in found if change.path not in clean]


def _same_mode(
    repo_path: str | Path,
    sha: str,
    path: str,
    parents: list[str],
    parent_paths: tuple[str, str],
) -> bool:
    """Whether the merge's file has a mode one of its parents' files has."""

    def mode(revision: str, name: str) -> str | None:
        listed = run_git(repo_path, "ls-tree", revision, "--", name, check=False)
        line = listed.stdout.split("\t", 1)[0].split()
        return line[0] if listed.returncode == 0 and line else None

    result = mode(sha, path)
    return result is not None and result in {
        mode(parent, name) for parent, name in zip(parents, parent_paths)
    }


def _with_combined_hunks(
    repo_path: str | Path, sha: str, found: list[FileChange]
) -> list[FileChange]:
    """The changes of a merge that have a hunk of their own (a combined diff names them)."""

    code, raw = git_bytes(
        repo_path, ["diff-tree", "-r", "--cc", "-p", "--no-commit-id", "--no-color", sha]
    )
    if code != 0:
        raise GitError(f"git could not read the combined diff of merge {sha} in {repo_path}")
    headers = {
        line[len("diff --cc "):]
        for line in _decode(raw).splitlines()
        if line.startswith("diff --cc ")
    }
    if any(header.startswith('"') for header in headers):
        # A path git quotes: it is not matched by name, so none is dropped.
        return found
    return [change for change in found if change.path in headers]


def own_commit_paths(
    repo_path: str | Path,
    *,
    before: str | None,
    after: str,
    default_branch: str,
    edited_merges_only: bool = False,
) -> list[str]:
    """The paths of ``own_commit_changes``, in order (a rename lists both)."""

    paths: dict[str, None] = {}
    for change in own_commit_changes(
        repo_path,
        before=before,
        after=after,
        default_branch=default_branch,
        edited_merges_only=edited_merges_only,
    ):
        if change.old_path:
            paths.setdefault(change.old_path, None)
        paths.setdefault(change.path, None)
    return list(paths)


def _diff_changes(
    repo_path: str | Path,
    revisions: list[str],
    *,
    tree_command: list[str] | None = None,
) -> list[FileChange]:
    """The files one ``git diff`` of ``revisions`` changes, with counts and kinds.

    ``tree_command`` replaces ``diff`` with a ``diff-tree`` form (with its own
    flags) to read one commit's changes.
    """

    base = tree_command or ["diff"]
    range_arg = " ".join(revisions)
    code, numstat = git_bytes(repo_path, [*base, "-r", "--numstat", "-z", "-M", *revisions, "--"])
    if code != 0:
        raise GitError(f"git could not compare {range_arg} in {repo_path}")
    code, name_status = git_bytes(
        repo_path, [*base, "-r", "--name-status", "-z", "-M", *revisions, "--"]
    )
    if code != 0:
        raise GitError(f"git could not compare {range_arg} in {repo_path}")

    counts: dict[str, tuple[int, int, bool]] = {}
    tokens = _decode(numstat).split("\0")
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if not token:
            continue
        parts = token.split("\t", 2)
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        if path == "":
            path = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 2
        binary = added == "-" or deleted == "-"
        counts[path] = (
            int(added) if added.isdigit() else 0,
            int(deleted) if deleted.isdigit() else 0,
            binary,
        )
    return _parse_name_status(_decode(name_status), counts)


def _parse_name_status(
    text: str, counts: dict[str, tuple[int, int, bool]]
) -> list[FileChange]:
    """The ``FileChange`` records of ``--name-status -z`` output.

    A combined diff (a merge) writes one status letter per parent (``MM``):
    the change is ``added`` when every letter is ``A``, ``deleted`` when
    every one is ``D``, otherwise ``modified``.
    """

    changes: list[FileChange] = []
    tokens = text.split("\0")
    i = 0
    while i < len(tokens):
        code_text = tokens[i]
        i += 1
        if not code_text:
            continue
        kind = code_text[0]
        if kind in ("R", "C") and len(code_text) <= 4 and code_text[1:].isdigit():
            old_path = tokens[i] if i < len(tokens) else ""
            path = tokens[i + 1] if i + 1 < len(tokens) else ""
            i += 2
        else:
            old_path = None
            path = tokens[i] if i < len(tokens) else ""
            i += 1
        if not path:
            continue
        if len(code_text) > 1 and not code_text[1:].isdigit():
            letters = set(code_text)
            kind = "A" if letters == {"A"} else "D" if letters == {"D"} else "M"
        added_n, deleted_n, binary = counts.get(path, (0, 0, False))
        changes.append(
            FileChange(
                path=path,
                status=_STATUS_NAMES.get(kind, "modified") if kind != "C" else "added",
                added=added_n,
                deleted=deleted_n,
                binary=binary,
                old_path=old_path if kind == "R" else None,
            )
        )
    return changes


@dataclass(frozen=True, slots=True)
class CommitLine:
    """One commit: its full sha and its subject."""

    sha: str
    subject: str


def commits_between(repo_path: str | Path, from_sha: str, to_ref: str) -> list[CommitLine]:
    """Return the commits in ``to_ref`` that ``from_sha`` lacks, oldest first.

    Raises ``GitError`` when git cannot list them.
    """

    result = run_git(
        repo_path, "log", "--reverse", "--format=%H%x00%s", f"{from_sha}..{to_ref}", "--"
    )
    lines: list[CommitLine] = []
    for line in result.stdout.splitlines():
        sha, _, subject = line.partition("\0")
        if sha:
            lines.append(CommitLine(sha=sha, subject=subject))
    return lines


def commit_exists(repo_path: str | Path, sha: str) -> bool:
    """Whether the repository still has the commit (a reset and a garbage collection lose one)."""

    return (
        run_git(repo_path, "cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0
    )


def resolve_commit(repo_path: str | Path, rev: str) -> str | None:
    """The full name of the commit ``rev`` names (a short sha, a ref), or None when it names none."""

    value = (rev or "").strip()
    if not value or value.startswith("-"):
        return None
    result = run_git(repo_path, "rev-parse", "--verify", "--quiet", f"{value}^{{commit}}", check=False)
    return result.stdout.strip() or None if result.returncode == 0 else None


def commit_parents(repo_path: str | Path, sha: str) -> list[str]:
    """The parents of a commit, the first parent first; empty for a root commit."""

    result = run_git(repo_path, "rev-list", "--parents", "-n", "1", sha)
    return result.stdout.split()[1:]


def commit_time(repo_path: str | Path, sha: str) -> datetime:
    """When a commit was committed (its committer date), in UTC."""

    result = run_git(repo_path, "show", "-s", "--format=%cI", sha)
    return datetime.fromisoformat(result.stdout.strip()).astimezone(timezone.utc)


def is_ancestor(repo_path: str | Path, ancestor: str, descendant: str) -> bool:
    """Return whether ``ancestor`` is in the history of ``descendant``.

    Raises ``GitError`` when git cannot say (exit 1 is "no"; anything else is
    an error, such as an unknown revision).
    """

    code = run_git(
        repo_path, "merge-base", "--is-ancestor", ancestor, descendant, check=False
    ).returncode
    if code == 0:
        return True
    if code == 1:
        return False
    raise GitError(f"git could not tell whether {ancestor} is in the history of {descendant} in {repo_path}")


def file_diff(
    repo_path: str | Path,
    *,
    base_branch: str,
    branch_name: str,
    change: FileChange,
) -> str:
    """Return the unified diff of one changed file, as text.

    The path is passed as a literal pathspec after ``--`` (never parsed as a
    glob, a revision or an option); a rename names both paths so git shows it
    as a rename.
    """

    paths = [change.path] if change.old_path is None else [change.old_path, change.path]
    code, output = git_bytes(
        repo_path,
        [
            "--literal-pathspecs",
            "diff",
            "-M",
            f"{base_branch}...{branch_name}",
            "--",
            *paths,
        ],
    )
    if code != 0:
        raise GitError(f"git could not diff {change.path} in {repo_path}")
    return _decode(output)


def _looks_like_merge_conflict(detail: str) -> bool:
    normalized = detail.lower()
    return (
        "conflict (" in normalized
        or "automatic merge failed" in normalized
        or "fix conflicts and then commit" in normalized
    )


@dataclass(frozen=True)
class _ReflogEntry:
    """One move of a ref, as its reflog records it."""

    sha: str
    """The commit the ref moved to."""
    moment: int
    """When it moved (unix seconds: git keeps no finer time)."""
    operation: str
    """What git wrote before the first ``": "`` (``commit``, ``reset``...)."""
    fast_forward: bool
    """A ``merge`` or ``pull`` that git says was a fast-forward."""
    merge_made: bool = False
    """A ``merge`` or ``pull`` that git says made a merge commit."""


# Operations that move a ref to a commit that already exists and never make
# one. A ``rebase`` start or finish only moves the ref; the commits a rebase
# makes are its picks, which a worktree's HEAD reflog records (git 2.25 writes
# both a pick and the start as ``rebase``, which therefore counts as making).
_ADOPTING_OPERATIONS = frozenset(
    {
        "branch",
        "checkout",
        "reset",
        "rebase finished",
        "rebase (start)",
        "rebase (finish)",
        "rebase (abort)",
        "rebase -i (start)",
        "rebase -i (finish)",
        "rebase -i (abort)",
    }
)


def _makes_commit(entry: _ReflogEntry) -> bool:
    """Whether the entry records its commit as made where the ref is.

    Only the operation is compared, never the commit message or branch name
    git writes after it, and an operation not known to adopt counts as making.
    """

    if entry.fast_forward:
        return False
    return entry.operation not in _ADOPTING_OPERATIONS


_COMMITTING_OPERATIONS = frozenset(
    {
        "commit",
        "commit (initial)",
        "commit (amend)",
        "commit (merge)",
        "cherry-pick",
        "revert",
        "rebase (pick)",
        "rebase (reword)",
        "rebase (edit)",
        "rebase (squash)",
        "rebase (fixup)",
        "rebase (continue)",
        "rebase -i (pick)",
        "rebase -i (reword)",
        "rebase -i (edit)",
        "rebase -i (squash)",
        "rebase -i (fixup)",
        "rebase -i (continue)",
    }
)


def _is_merge_operation(operation: str) -> bool:
    return operation.startswith("merge ") or operation == "pull" or operation.startswith("pull ")


def _surely_makes_commit(entry: _ReflogEntry) -> bool:
    """Whether the entry's operation is one known to make the commit it records.

    A commit, an amend, a cherry-pick, a revert, a merge or pull that git
    says made a merge commit, or a rebase pick/reword/edit/squash/fixup/continue
    on git 2.26+ or interactive ``rebase -i`` (FOR-153). Bare ``rebase`` is not:
    git 2.25 writes its start (which names the commit it rebases onto) and its
    picks alike. Nor is a ``pull --rebase``, which git 2.25 writes as
    ``pull ...: checkout <sha>`` at its start and ``pull ...: <message>`` at
    its picks.
    """

    if entry.operation in _COMMITTING_OPERATIONS:
        return True
    return entry.merge_made


def _parse_reflog_entry(line: str) -> _ReflogEntry | None:
    sha, _, rest = line.partition(" ")
    selector, _, subject = rest.partition(" ")
    # ``feat/a@{1795968187}``: the time the ref moved to ``sha``.
    stamp = selector.rpartition("@{")[2].rstrip("}")
    if len(sha) < 40 or not stamp.isdigit():
        return None
    operation = subject.partition(": ")[0]
    # ``merge <what>: Fast-forward`` and ``pull <args>: Fast-forward``: what
    # follows the last ``": "`` is git's own account of how it merged (a ref
    # name has no colon in it; a commit message only follows ``commit:``).
    merging = _is_merge_operation(operation)
    fast_forward = merging and subject.endswith(": Fast-forward")
    merge_made = merging and subject.rpartition(": ")[2].startswith("Merge made by ")
    return _ReflogEntry(sha, int(stamp), operation, fast_forward, merge_made)


def _reflog(repo_path: str | Path, ref: str) -> list[_ReflogEntry] | None:
    """The ref's reflog, oldest first; None when there is none or it can't be read."""

    result = run_git(
        repo_path, "reflog", "show", "--date=unix", "--format=%H %gd %gs", ref, "--", check=False
    )
    if result.returncode != 0:
        return None
    entries: list[_ReflogEntry] = []
    for line in result.stdout.splitlines():
        entry = _parse_reflog_entry(line)
        if entry is None:
            return None
        entries.append(entry)
    entries.reverse()
    return entries or None


def _first_had(
    repo_path: str | Path,
    entries: list[_ReflogEntry],
    candidates: set[str],
    exclusions: list[str],
) -> dict[str, int] | None:
    """For each candidate, the index of the first entry whose tip contains it.

    "Contains" is reachability from the tip, so commits that arrived several
    at a time (a merge, a push, a rebase) are found at the entry that brought
    them. None on a git error.
    """

    first: dict[str, int] = {}
    contents: dict[str, set[str]] = {}
    for index, entry in enumerate(entries):
        if len(first) == len(candidates):
            break
        if entry.sha not in contents:
            listed = run_git(repo_path, "rev-list", entry.sha, *exclusions, check=False)
            if listed.returncode != 0:
                return None
            contents[entry.sha] = candidates.intersection(listed.stdout.split())
        for sha in contents[entry.sha]:
            first.setdefault(sha, index)
    return first


def _worktree_of_branch(repo_path: str | Path, branch: str) -> str | None:
    """The worktree that has ``branch`` checked out, if any."""

    result = run_git(repo_path, "worktree", "list", "--porcelain", check=False)
    if result.returncode != 0:
        return None
    path: str | None = None
    for line in result.stdout.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree ") :]
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def _own_worktree(repo_path: str | Path, tree: str | Path) -> bool:
    """Whether ``tree`` is a linked worktree of ``repo_path``'s repository.

    A linked worktree has a git directory of its own, and with it a HEAD
    reflog of its own; the repository's main checkout does not count, since
    an operator may commit there too.
    """

    def dirs(path: str | Path) -> tuple[Path, Path] | None:
        result = run_git(
            path, "rev-parse", "--absolute-git-dir", "--git-common-dir", check=False
        )
        lines = result.stdout.splitlines()
        if result.returncode != 0 or len(lines) != 2:
            return None
        git_dir = Path(lines[0]).resolve()
        common = Path(lines[1])
        if not common.is_absolute():
            common = Path(path) / common
        return git_dir, common.resolve()

    try:
        mine = dirs(tree)
        theirs = dirs(repo_path)
    except (GitError, OSError):
        return False
    if mine is None or theirs is None:
        return False
    git_dir, common = mine
    return common == theirs[1] and git_dir != common


def task_commits_on_default_branch(
    repo_path: str,
    *,
    task_branch: str,
    default_branch: str,
    default_shas_seen: tuple[str | None, ...],
    worktree_path: str | None = None,
) -> tuple[str, ...]:
    """Return this task's own commits that are already on the default branch.

    The default branch is allowed to move while a task runs: an operator
    commits to it, another task merges into it. What must not happen is the
    task's own work reaching it before the merge step, unreviewed.

    The candidates are the commits on both branches that were not on the
    default branch at any point the engine looked at it (``default_shas_seen``:
    when the step began and when the engine last refreshed the task branch
    from it). A candidate is the default branch's own only when there is
    evidence that the default branch had it first; without that evidence it is
    the task's. So the agent bringing the default branch's new commits into
    the task branch (a merge, a fast-forward, a reset, a rebase) is not a
    leak, and the task's commits reaching the default branch are, wherever
    they were made.

    The evidence is the two branches' reflogs. A branch "had" a commit from the
    first entry whose tip contains it (not only names it, so commits that
    arrived several at a time count too). The default branch's reflog is read
    from the first entry at a seen commit; the task branch's whole reflog is,
    and a commit its oldest entry already contains has no known first time.
    The default branch had it first when its time is earlier. Times are whole
    seconds; on a tie the commit is the task's when the task branch's reflog
    or its worktree's own HEAD reflog (``worktree_path``, else the worktree
    the branch is checked out in) records it as made there, and the default
    branch's otherwise. HEAD's reflog does not say which branch a commit was
    made on, so a commit the default branch's reflog shows made there (a
    commit, cherry-pick, revert or merge commit) is not taken from HEAD's
    reflog as made on the task. Only the operation git writes before a reflog
    entry's commit message or branch name is compared (``_makes_commit``).

    Before the times are compared (FOR-135): when the task has a worktree of
    its own (a linked worktree, not the repository's main checkout, where an
    operator may commit too) with a HEAD reflog of its own, a commit that
    reflog records as made there is the task's, whichever branch had it
    first. So a commit made in the task's worktree with HEAD detached or on
    another branch, put on the default branch and then merged into the task
    branch, is a leak. "Records as made there" means only an operation known
    to make the commit it names (``_surely_makes_commit``: a commit, an amend,
    a cherry-pick, a revert, a merge that made a merge commit, or a rebase pick
    on git 2.26+ / ``rebase -i``); a bare ``rebase`` entry is not enough, since
    git 2.25 writes a rebase's start, which names the commit it rebases onto,
    the same as its picks. Without a worktree of its own, or without its HEAD
    reflog, the rule above holds as it is.

    A missing or cut-off reflog on either branch (the default branch's names
    none of the seen commits), a commit a reflog never shows, or a git error
    is no evidence: such a candidate is the task's.
    """

    current = head_sha(repo_path, f"refs/heads/{default_branch}")
    task_tip = head_sha(repo_path, f"refs/heads/{task_branch}")
    if current is None or task_tip is None:
        return ()
    seen = [sha for sha in default_shas_seen if sha]
    if not seen or current in seen:
        return ()
    exclusions = [f"^{sha}" for sha in seen]
    own = run_git(repo_path, "rev-list", task_tip, *exclusions, check=False)
    if own.returncode != 0:
        return ()
    own_commits = own.stdout.split()
    if not own_commits:
        return ()
    still_off = run_git(
        repo_path, "rev-list", task_tip, *exclusions, f"^{current}", check=False
    )
    if still_off.returncode != 0:
        return ()
    off_default = set(still_off.stdout.split())
    on_both = [sha for sha in own_commits if sha not in off_default]
    if not on_both:
        return ()

    default_log = _reflog(repo_path, f"refs/heads/{default_branch}")
    task_log = _reflog(repo_path, f"refs/heads/{task_branch}")
    if default_log is None or task_log is None:
        return tuple(on_both)
    seen_set = set(seen)
    start = next((i for i, e in enumerate(default_log) if e.sha in seen_set), None)
    if start is None:
        return tuple(on_both)
    candidates = set(on_both)
    default_first = _first_had(repo_path, default_log[start:], candidates, exclusions)
    task_first = _first_had(repo_path, task_log, candidates, exclusions)
    if default_first is None or task_first is None:
        return tuple(on_both)

    tree = worktree_path or _worktree_of_branch(repo_path, task_branch)
    if tree and not Path(tree).is_dir():
        tree = None
    head_log = _reflog(tree, "HEAD") if tree else None
    # In a worktree of the task's own, what its HEAD reflog shows made there
    # is the task's, whichever branch had it first.
    made_in_own_tree: set[str] = set()
    if head_log and tree and _own_worktree(repo_path, tree):
        made_in_own_tree = {e.sha for e in head_log if _surely_makes_commit(e)}

    def made_on_task(sha: str) -> bool:
        if any(e.sha == sha and _makes_commit(e) for e in task_log):
            return True
        # A commit is made once: one the default branch's reflog shows made
        # there is the default branch's, whatever HEAD's reflog says of it.
        if any(e.sha == sha and _surely_makes_commit(e) for e in default_log):
            return False
        return any(e.sha == sha and _makes_commit(e) for e in head_log or ())

    leaked: list[str] = []
    for sha in on_both:
        if sha in made_in_own_tree:
            leaked.append(sha)
            continue
        on_default = default_first.get(sha)
        on_task = task_first.get(sha)
        if on_default is None or on_task is None or on_task == 0:
            leaked.append(sha)
            continue
        default_moment = default_log[start + on_default].moment
        task_moment = task_log[on_task].moment
        if default_moment < task_moment:
            continue
        if default_moment > task_moment or made_on_task(sha):
            leaked.append(sha)
    return tuple(leaked)


@dataclass(frozen=True)
class MergePreflightResult:
    """Result of merge preflight checks."""

    success: bool
    detail: str
    reason: str | None = None  # 'missing_source', 'missing_target', 'dirty_worktree', 'same_branch', 'no_delta', 'checkout_failed'


def merge_preflight(
    repo_path: str | Path,
    *,
    source_branch: str,
    target_branch: str,
    source_commit: str | None = None,
) -> MergePreflightResult:
    """Validate repository state before attempting a merge.

    When ``source_commit`` is given, the delta check compares that exact
    commit against ``target_branch`` rather than the live ``source_branch``
    tip.

    Checks:
    - source branch (and ``source_commit``, if given) exists
    - target branch exists
    - worktree is clean
    - source is not the same as target
    - source contains commits ahead of target
    """
    # Source must exist
    if not branch_exists(repo_path, source_branch):
        return MergePreflightResult(
            success=False,
            detail=f"Source branch {source_branch!r} does not exist.",
            reason="missing_source",
        )
    if source_commit is not None and head_sha(repo_path, f"{source_commit}^{{commit}}") is None:
        return MergePreflightResult(
            success=False,
            detail=f"Source commit {source_commit!r} does not exist.",
            reason="missing_source",
        )

    # Target must exist
    if not branch_exists(repo_path, target_branch):
        return MergePreflightResult(
            success=False,
            detail=f"Target branch {target_branch!r} does not exist.",
            reason="missing_target",
        )

    # Source and target must not be the same
    if source_branch == target_branch:
        return MergePreflightResult(
            success=False,
            detail="Source and target branch are the same.",
            reason="same_branch",
        )

    # Worktree must be clean
    if not is_worktree_clean(repo_path):
        return MergePreflightResult(
            success=False,
            detail="Worktree has uncommitted changes. Commit before merging.",
            reason="dirty_worktree",
        )

    # Source must have commits ahead of target
    source_ref = source_commit or source_branch
    result = run_git(
        repo_path,
        "log",
        "--oneline",
        f"{target_branch}..{source_ref}",
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return MergePreflightResult(
            success=False,
            detail=f"Source branch {source_branch!r} has no commits ahead of {target_branch!r}.",
            reason="no_delta",
        )

    return MergePreflightResult(success=True, detail="Merge preflight passed.")


def path_diff(repo_path: str | Path, from_sha: str, to_sha: str, path: str) -> str:
    """The unified diff of one path between two commits, as text.

    The path is a literal pathspec after ``--``, never parsed as a glob, a
    revision or an option.
    """

    code, output = git_bytes(
        repo_path, ["--literal-pathspecs", "diff", from_sha, to_sha, "--", path]
    )
    if code != 0:
        raise GitError(f"git could not diff {path} between {from_sha[:10]} and {to_sha[:10]} in {repo_path}")
    return _decode(output)


def read_file_at(repo_path: str | Path, ref: str, path: str) -> str | None:
    """A file as it is at ``ref``, or None when there is no such file there."""

    result = run_git(repo_path, "show", f"{ref}:{path}", check=False)
    return result.stdout if result.returncode == 0 else None


def files_at(repo_path: str | Path, ref: str) -> list[str]:
    """The paths of every file at ``ref``. Raises ``GitError`` when git cannot say."""

    code, output = git_bytes(repo_path, ["ls-tree", "-r", "-z", "--name-only", ref])
    if code != 0:
        raise GitError(f"git could not list the files at {ref[:12]} in {repo_path}")
    return [name.decode("utf-8", "replace") for name in output.split(b"\0") if name]


def tree_entry_at(repo_path: str | Path, ref: str, path: str) -> tuple[str, str] | None:
    """The mode and object name of a file as it is at ``ref``, or None when there is no such file there.

    Raises ``GitError`` when git cannot say (a ref it does not know, a failing
    repository): that is not the same as the file not being there.
    """

    code, output = git_bytes(repo_path, ["ls-tree", "-z", ref, "--", path])
    if code != 0:
        raise GitError(f"git could not read {path} at {ref[:12]} in {repo_path}")
    for entry in output.split(b"\0"):
        meta, _, name = entry.partition(b"\t")
        fields = meta.split()
        if len(fields) == 3 and fields[1] == b"blob" and name.decode("utf-8", "replace") == path:
            return fields[0].decode(), fields[2].decode()
    return None


def blob_at(repo_path: str | Path, ref: str, path: str) -> str | None:
    """The object name of a file as it is at ``ref``, or None when there is no such file there.

    Raises ``GitError`` when git cannot say.
    """

    entry = tree_entry_at(repo_path, ref, path)
    return entry[1] if entry else None


def read_blob(repo_path: str | Path, blob: str) -> bytes | None:
    """The bytes of one stored file version, or None when the repository no longer has it."""

    code, output = git_bytes(repo_path, ["cat-file", "blob", blob])
    return output if code == 0 else None


def keep_object(repo_path: str | Path, ref: str, sha: str) -> None:
    """Point ``ref`` at an object so that a garbage collection keeps it."""

    run_git(repo_path, "update-ref", ref, sha)


def drop_kept_objects(repo_path: str | Path, prefix: str) -> int:
    """Delete every ref under ``prefix`` (the refs ``keep_object`` made); returns how many.

    Raises ``GitError`` when listing or deleting a ref fails so callers know
    which keep-refs were left behind.
    """

    listed = run_git(repo_path, "for-each-ref", "--format=%(refname)", prefix.rstrip("/") + "/", check=True)
    names = [name for name in listed.stdout.splitlines() if name.strip()]
    removed = 0
    failed: list[str] = []
    for name in names:
        result = run_git(repo_path, "update-ref", "-d", name, check=False)
        if result.returncode == 0:
            removed += 1
        else:
            detail = result.stderr or result.stdout or "update-ref failed"
            failed.append(f"{name} ({detail})")
    if failed:
        raise GitError(f"could not remove kept refs in {repo_path}: {', '.join(failed)}")
    return removed


def merge_file_bytes(ours: bytes, base: bytes, theirs: bytes) -> bytes | None:
    """The three-way merge of one file's versions, or None when the merge conflicts."""

    with tempfile.TemporaryDirectory() as tmp:
        names = []
        for label, data in (("ours", ours), ("base", base), ("theirs", theirs)):
            target = Path(tmp) / label
            target.write_bytes(data)
            names.append(str(target))
        result = run_clean(
            ["git", "merge-file", "-p", *names], capture_output=True, check=False
        )
    return result.stdout if result.returncode == 0 else None


@dataclass(frozen=True, slots=True)
class CarriedWork:
    """A branch whose work reached the default branch through another branch's merge."""

    #: The commit on the default branch's first-parent line that brought the work in.
    merge_sha: str
    #: The default branch's commit before that merge (its first parent).
    target_before: str
    #: The branch's last commit of its own, which the merge holds.
    work_sha: str
    #: The merge commit's subject line.
    subject: str


def carried_by_merge(repo_path: str | Path, branch: str, default_branch: str) -> CarriedWork | None:
    """The merge that carried ``branch``'s work into ``default_branch``, or None.

    A branch is carried when nothing of it is left to merge and its work came
    in through a merge on the default branch's first-parent line, as when
    another task merged this branch into its own and was merged first:

    - every commit of the branch that is not a merge is on the default branch,
      and the branch's tree adds nothing to its merge base with it (merges of
      the default branch into the branch, as bringing it up to date makes, are
      allowed; one that changed a file is not);
    - its work, the first commit that is not a merge along its first parents,
      is not itself a commit of the default branch's first-parent line;
    - the merge that brought it in has not been reverted since.

    The second condition keeps a branch with no work of its own (its last
    commit is where it was made from) out: such a branch is not delivered,
    it is empty. A branch fast-forwarded onto the default branch by hand is
    not recognised either; its merge is recorded by hand.

    Returns None when git cannot say.
    """

    tip = f"refs/heads/{default_branch}"
    try:
        head = resolve_commit(repo_path, f"refs/heads/{branch}")
        if head is None or resolve_commit(repo_path, tip) is None:
            return None
        own = run_git(repo_path, "rev-list", "--no-merges", "-n", "1", f"{tip}..{head}", check=False)
        if own.returncode != 0 or own.stdout.strip():
            return None
        left = run_git(repo_path, "diff", "--quiet", f"{tip}...{head}", check=False)
        if left.returncode != 0:
            return None
        work = head
        parents = commit_parents(repo_path, work)
        while len(parents) > 1:
            work = parents[0]
            parents = commit_parents(repo_path, work)
        if not is_ancestor(repo_path, work, tip):
            return None
        # The default branch's first-parent line, newest first, back to the
        # first commit that already held the work (excluded by ``^work``).
        line = run_git(repo_path, "rev-list", "--first-parent", tip, f"^{work}").stdout.split()
        if not line:
            # The work is the default branch's tip: it is on the line itself.
            return None
        # Holding the work is true from some commit of the line onwards: find
        # the oldest that does.
        low, high = 0, len(line) - 1
        if not is_ancestor(repo_path, work, line[low]):
            return None
        while low < high:
            middle = (low + high + 1) // 2
            if is_ancestor(repo_path, work, line[middle]):
                low = middle
            else:
                high = middle - 1
        merge_sha = line[low]
        merge_parents = commit_parents(repo_path, merge_sha)
        if not merge_parents or merge_parents[0] == work or is_ancestor(repo_path, work, merge_parents[0]):
            # The work is a commit of the line: it was made there, not carried.
            return None
        if _reverted_since(repo_path, merge_sha, tip):
            # The merge that brought the work in was taken back: nothing carries it now.
            return None
        subject = run_git(repo_path, "show", "-s", "--format=%s", merge_sha).stdout.strip()
    except (GitError, OSError):
        return None
    return CarriedWork(merge_sha=merge_sha, target_before=merge_parents[0], work_sha=work, subject=subject)


@dataclass(frozen=True, slots=True)
class MergeOf:
    """The merge on the default branch whose second parent is a given commit."""

    #: The merge commit, on the default branch's first-parent line.
    merge_sha: str
    #: The default branch's commit before it (its first parent).
    target_before: str
    #: The merge commit's subject line.
    subject: str


def merge_of(repo_path: str | Path, commit: str, default_branch: str) -> MergeOf | None:
    """The merge commit on ``default_branch``'s first-parent line that merged ``commit`` itself, or None.

    ``commit`` is one of the merge's parents after the first: the commit a
    ``git merge --no-ff`` of it made, as the merge step's does. A merge that
    brought it in through another branch, or one taken back since by a revert
    that still stands, is not it. Returns None when git cannot say.
    """

    tip = f"refs/heads/{default_branch}"
    try:
        if not commit or resolve_commit(repo_path, tip) is None:
            return None
        # The first-parent line back to the first commit ``commit`` already
        # holds: a merge of ``commit`` is not in its history, so it is here.
        listed = run_git(
            repo_path, "rev-list", "--first-parent", "--parents", tip, f"^{commit}", check=False
        )
        if listed.returncode != 0:
            return None
        for line in listed.stdout.splitlines():
            sha, *parents = line.split()
            if len(parents) > 1 and commit in parents[1:]:
                if _reverted_since(repo_path, sha, tip):
                    return None
                subject = run_git(repo_path, "show", "-s", "--format=%s", sha).stdout.strip()
                return MergeOf(merge_sha=sha, target_before=parents[0], subject=subject)
    except (GitError, OSError):
        return None
    return None


def _reverted_since(repo_path: str | Path, sha: str, tip: str) -> bool:
    """Whether a later commit of ``tip``'s first-parent line reverts ``sha`` and still stands.

    Read from the line git writes in a revert's message (``This reverts commit
    <sha>``); a revert that was itself reverted does not count.
    """

    found = run_git(
        repo_path,
        "log",
        "--first-parent",
        "--format=%H",
        "--fixed-strings",
        f"--grep=This reverts commit {sha}",
        f"{sha}..{tip}",
        check=False,
    )
    if found.returncode != 0:
        return False
    return any(not _reverted_since(repo_path, revert, tip) for revert in found.stdout.split())
