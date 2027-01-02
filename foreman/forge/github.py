"""GitHub: what Actions said of the pushes to a branch, by its public REST API.

Two calls, both reads: the workflow runs of a branch, and the jobs of a run
(https://docs.github.com/en/rest/actions/workflow-runs and ``.../workflow-jobs``,
read on 2027-01-02). A request carries the repository's address, a plain client
name and, where there is one, the token: nothing about a project or a person.

An address in an answer is never followed: a redirect is an error, and a run's
and a job's page are written here from their numbers.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode

from ..domain.ci import FAILING_WORDS, JOBS_KEPT, CiJob, CiRun, outside_text
from .address import ForgeRepository
from .reading import LIMITED, MOVED, NONSENSE, NOT_THERE, REFUSED, UNREACHABLE, ForgeError, Listing

API = "https://api.github.com"
#: The version of the API whose answers are read here.
API_VERSION = "2022-11-28"
#: GitHub refuses a request without a client's name. This one says only what asks.
USER_AGENT = "foreman"

#: How long GitHub may be silent, and how long one answer may take in all.
SILENCE_SECONDS = 10.0
ANSWER_SECONDS = 30.0
#: The longest answer that is read. Fifty runs are about 600 KB.
LONGEST_ANSWER = 8 * 1024 * 1024
#: The runs asked for at once: GitHub gives the newest first, and 100 at most.
RUNS_ASKED = 50
JOBS_ASKED = 100
#: A limit that is said to last longer than GitHub's hour is not believed.
LONGEST_CLOSED = timedelta(hours=2)

_COMMIT = re.compile(r"^[0-9a-f]{40,64}$")
#: What a header may hold. Anything else would be quoted in the error it makes.
_TOKEN = re.compile(r"^[\x21-\x7e]{1,1000}$")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is an error: following one would take the token where the answer says."""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def is_a_token(text: str) -> bool:
    """Whether ``text`` can be sent as a token at all."""

    return bool(_TOKEN.match(text))


class GitHub:
    """One repository at github.com. Each call is one request, and raises ``ForgeError`` when it fails."""

    def __init__(
        self,
        repository: ForgeRepository,
        *,
        token: str | None = None,
        api: str = API,
        now: Callable[[], datetime] | None = None,
        silence_seconds: float = SILENCE_SECONDS,
        answer_seconds: float = ANSWER_SECONDS,
    ) -> None:
        if token is not None and not is_a_token(token):
            raise ValueError("not a token")
        self._repository = repository
        self._token = token
        self._api = api.rstrip("/")
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._silence, self._longest = silence_seconds, answer_seconds
        self._opener = urllib.request.build_opener(_NoRedirect)
        self.closed_until: datetime | None = None

    def __repr__(self) -> str:
        return f"GitHub({self._repository}{', with a token' if self._token else ''})"

    def pushed_runs(self, branch: str) -> Listing:
        query = {"branch": branch, "event": "push", "exclude_pull_requests": "true", "per_page": RUNS_ASKED}
        answer = self._get(f"actions/runs?{urlencode(query, quote_via=quote)}")
        listed = _field(answer, "workflow_runs", list)
        runs = [self._run(item) for item in listed]
        # Asked for, and looked at all the same: a fork's branch may have the same name.
        kept = tuple(run for run, item in zip(runs, listed) if item.get("event") == "push" and item.get("head_branch") == branch)
        return Listing(kept, cut=len(listed) >= RUNS_ASKED)

    def failed_jobs(self, run: CiRun) -> tuple[CiJob, ...]:
        answer = self._get(f"actions/runs/{run.id}/jobs?filter=latest&per_page={JOBS_ASKED}")
        failed = []
        for job in _field(answer, "jobs", list):
            number, name = _field(job, "id", int), _field(job, "name", str)
            if job.get("conclusion") in FAILING_WORDS:
                failed.append(CiJob(outside_text(name) or "a job without a name", f"{run.url}/job/{number}"))
        return tuple(failed[:JOBS_KEPT])

    def _run(self, item: Any) -> CiRun:
        number = _field(item, "id", int)
        commit = _field(item, "head_sha", str)
        created = _field(item, "created_at", str)
        name = outside_text(item.get("name") or item.get("path")) or "a workflow without a name"
        if not _COMMIT.match(commit):
            raise _nonsense()
        try:
            at = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            raise _nonsense() from None
        ended = _field(item, "status", str) == "completed"
        return CiRun(
            id=number,
            commit=commit,
            workflow=str(item.get("workflow_id") or name),
            name=name,
            url=f"https://{self._repository}/actions/runs/{number}",
            ended=ended,
            # Ended without a word is not a pass: ``judge`` reads a word it does not know as no result.
            word=(_field(item, "conclusion", str) if item.get("conclusion") is not None else "no word") if ended else "",
            created_at=at if at.tzinfo else at.replace(tzinfo=timezone.utc),
        )

    # ── one request ──────────────────────────────────────────────────────

    def _get(self, path: str) -> dict[str, Any]:
        """What GitHub answers to one GET of the repository, as an object."""

        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": API_VERSION,
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        address = f"{self._api}/repos/{self._repository.owner}/{self._repository.name}/{path}"
        request = urllib.request.Request(address, headers=headers, method="GET")
        self.closed_until = None
        deadline = time.monotonic() + self._longest
        try:
            with self._opener.open(request, timeout=self._silence) as response:
                self._note_what_is_left(response.headers)
                body = self._read(response, deadline)
        except urllib.error.HTTPError as error:
            with error:
                raise self._refusal(error.code, error.headers) from None
        except (OSError, http.client.HTTPException, ValueError):
            # The error may quote the request, so it is not said.
            raise ForgeError(UNREACHABLE, "GitHub did not answer.") from None
        try:
            answer = json.loads(body)
        except (ValueError, RecursionError):
            raise _nonsense() from None
        if not isinstance(answer, dict):
            raise _nonsense()
        return answer

    @staticmethod
    def _read(response: Any, deadline: float) -> bytes:
        """The whole answer, if it is not too long and does not come too slowly."""

        body = bytearray()
        while True:
            # ``read1`` gives what has come, so a trickle is seen for what it is.
            part = response.read1(65536)
            if not part:
                return bytes(body)
            body += part
            if len(body) > LONGEST_ANSWER:
                raise ForgeError(NONSENSE, "GitHub's answer was too long to read.")
            if time.monotonic() > deadline:
                raise ForgeError(UNREACHABLE, "GitHub answered too slowly.")

    def _refusal(self, status: int, headers: Any) -> ForgeError:
        self._note_what_is_left(headers)
        if status in (403, 429):
            wait = _whole(headers.get("Retry-After"))
            if wait is not None:
                self._close(self._now() + timedelta(seconds=wait))
            if self.closed_until is not None or status == 429:
                who = "this token" if self._token else "this server without a token"
                return ForgeError(
                    LIMITED, f"GitHub has had as many requests from {who} as it allows for now.", not_before=self.closed_until
                )
        if status == 404:
            return ForgeError(NOT_THERE, "GitHub says there is no such repository, which is what it says of a private one too.")
        if status == 401 or (status == 403 and self._token):
            return ForgeError(REFUSED, "GitHub does not accept the token.")
        if status in (301, 302, 307, 308):
            return ForgeError(MOVED, "The repository has moved at GitHub, and the remote still has its old address.")
        return ForgeError(UNREACHABLE, f"GitHub answered with an error (HTTP {status}).")

    def _note_what_is_left(self, headers: Any) -> None:
        """Keep the moment GitHub allows more requests, when it allows none until then."""

        if _whole(headers.get("X-RateLimit-Remaining")) == 0:
            reset = _whole(headers.get("X-RateLimit-Reset"))
            self._close(
                datetime.fromtimestamp(reset, timezone.utc)
                if reset is not None and reset < 1 << 33
                else self._now() + timedelta(hours=1)
            )

    def _close(self, until: datetime) -> None:
        until = min(until, self._now() + LONGEST_CLOSED)
        self.closed_until = max(until, self.closed_until) if self.closed_until else until


def _nonsense() -> ForgeError:
    return ForgeError(NONSENSE, "GitHub's answer could not be understood.")


def _field(item: Any, name: str, kind: type) -> Any:
    """A field of an answer that has to be there, of its kind."""

    value = item.get(name) if isinstance(item, dict) else None
    if not isinstance(value, kind) or isinstance(value, bool):
        raise _nonsense()
    return value


def _whole(text: str | None) -> int | None:
    return int(text) if text is not None and re.fullmatch(r"\d{1,12}", text.strip()) else None
