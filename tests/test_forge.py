"""Reading a forge: what an address names, what GitHub is asked, and what its answers are taken for (ADR ci-on-the-default-branch)."""

from __future__ import annotations

import time
import unittest
from datetime import datetime, timedelta, timezone

from ci_support import START, StandInForge
from foreman.domain.ci import CiJob, CiRun, judge, look_again_after, names_of, outside_text
from foreman.forge import ForgeError, ForgeRepository, GitHub, NotAForge, read_address
from foreman.forge.github import is_a_token

COMMIT = "a" * 40
SHOP = ForgeRepository("github.com", "olga", "shop")


class AddressTests(unittest.TestCase):
    def test_every_way_to_write_a_github_address_names_the_repository(self) -> None:
        for address in (
            "https://github.com/olga/shop.git",
            "https://github.com/olga/shop",
            "https://www.github.com/olga/shop/",
            "https://olga:ghp_secret@github.com/olga/shop.git",
            "ssh://git@github.com/olga/shop.git",
            "ssh://git@ssh.github.com:443/olga/shop.git",
            "git@github.com:olga/shop.git",
            "git://GitHub.com/olga/shop.git",
        ):
            with self.subTest(address=address):
                self.assertEqual(read_address(address), SHOP)

    def test_anything_else_says_why_it_is_not_read_and_shows_no_login(self) -> None:
        for address, why in {
            "https://gitlab.com/olga/shop.git": "gitlab.com",
            "https://olga:glpat-secret@gitlab.example/olga/shop.git": "gitlab.example",
            "git@gitlab.com:olga/shop.git": "gitlab.com",
            "https://github.com.evil.example/olga/shop": "github.com.evil.example",
            "/srv/git/shop.git": "a folder",
            "../shop.git": "a folder",
            "file:///srv/git/shop.git": "a folder",
            "C:\\git\\shop": "a folder",
            "https://github.com/olga": "does not name a repository",
            "https://github.com/olga/shop/../../x": "does not name a repository",
            "https://github.com/olga/sh%20op": "does not name a repository",
        }.items():
            with self.subTest(address=address):
                read = read_address(address)
                self.assertIsInstance(read, NotAForge)
                self.assertIn(why, read.why)
                self.assertNotIn("secret", read.why)


class GitHubCase(unittest.TestCase):
    def setUp(self) -> None:
        self.forge = StandInForge()
        self.addCleanup(self.forge.close)
        self.github = self.reader()

    def reader(self, token: str | None = None) -> GitHub:
        return GitHub(SHOP, token=token, api=self.forge.url, now=lambda: START, silence_seconds=0.3, answer_seconds=0.6)

    def refused(self, kind: str) -> ForgeError:
        with self.assertRaises(ForgeError) as caught:
            self.github.pushed_runs("main")
        self.assertEqual(caught.exception.kind, kind)
        return caught.exception


class RequestTests(GitHubCase):
    def whole(self, path: str, *more: str) -> bytes:
        host = self.forge.url.removeprefix("http://")
        lines = [
            f"GET {path} HTTP/1.1", "Accept-Encoding: identity", f"Host: {host}", "Accept: application/vnd.github+json",
            "User-Agent: foreman", "X-Github-Api-Version: 2022-11-28", *more, "Connection: close", "", "",
        ]
        return "\r\n".join(lines).encode()

    def test_a_request_holds_the_repository_s_address_and_a_plain_client_name_and_nothing_else(self) -> None:
        run = self.github.pushed_runs("main")
        self.assertEqual(run.runs, ())
        self.forge.ran(COMMIT, "failure", failed=("tests",))
        self.github.failed_jobs(self.github.pushed_runs("main").runs[0])
        listing = "/repos/olga/shop/actions/runs?branch=main&event=push&exclude_pull_requests=true&per_page=50"
        self.assertEqual(
            self.forge.requests,
            [
                self.whole(listing), self.whole(listing),
                self.whole("/repos/olga/shop/actions/runs/1000/jobs?filter=latest&per_page=100"),
            ],
        )

    def test_with_a_token_the_request_has_that_and_nothing_more(self) -> None:
        self.reader("ghp_abc123").pushed_runs("main")
        self.assertEqual(
            self.forge.requests,
            [
                self.whole(
                    "/repos/olga/shop/actions/runs?branch=main&event=push&exclude_pull_requests=true&per_page=50",
                    "Authorization: Bearer ghp_abc123",
                )
            ],
        )

    def test_a_branch_s_name_cannot_change_the_request(self) -> None:
        self.github.pushed_runs("a b&per_page=1\r\nX-Evil: 1#/é")
        self.assertIn("?branch=a%20b%26per_page%3D1%0D%0AX-Evil%3A%201%23/%C3%A9&event=push", self.forge.paths()[0].replace("%2F", "/"))
        self.assertNotIn(b"X-Evil: 1", self.forge.requests[0])

    def test_what_cannot_be_a_header_is_not_a_token_and_is_not_repeated(self) -> None:
        for text in ("", "two words", "line\nbreak", "é", "x" * 2000):
            self.assertFalse(is_a_token(text))
            with self.assertRaises(ValueError) as caught:
                self.reader(text)
            self.assertEqual(str(caught.exception), "not a token")
        self.assertNotIn("ghp_abc", repr(self.reader("ghp_abc")))

    def test_a_redirect_is_not_followed_so_the_token_goes_nowhere_else(self) -> None:
        elsewhere = StandInForge()
        self.addCleanup(elsewhere.close)
        self.forge.instead = (301, {"Location": f"{elsewhere.url}/repositories/1/actions/runs"}, b"{}")
        self.github = self.reader("ghp_abc")
        self.assertIn("moved", str(self.refused("moved")))
        self.assertEqual(elsewhere.requests, [])


class AnswerTests(GitHubCase):
    def test_addresses_are_built_and_names_are_cleaned(self) -> None:
        self.forge.ran(COMMIT, "failure", failed=("tests \x1b[31m(3.12)\u202e\n" + "x" * 300,))
        job = self.github.failed_jobs(self.github.pushed_runs("main").runs[0])[0]
        self.assertEqual(job.url, "https://github.com/olga/shop/actions/runs/1000/job/10000")
        self.assertTrue(job.name.startswith("tests [31m(3.12) xxx"))
        self.assertEqual(len(job.name), 120)

    def test_another_branch_or_event_in_the_answer_is_left_out(self) -> None:
        self.forge.ran(COMMIT, "success", head_branch="other")
        self.forge.ran(COMMIT, "success", event="pull_request")
        self.assertEqual(self.github.pushed_runs("main").runs, ())

    def test_nonsense_is_said_to_be_nonsense(self) -> None:
        run = self.forge.ran(COMMIT, "success")
        for body in (
            b"<html>Hello</html>", b"[]", b"{}", b'{"workflow_runs": {}}', b'{"workflow_runs": [1]}', b"\xff\xfe", b"[" * 100_000,
        ):
            with self.subTest(body=body[:20]):
                self.forge.instead = (200, {}, body)
                self.refused("nonsense")
        self.forge.instead = None
        for field, value in {"head_sha": "main; rm -rf", "id": "1000/../..", "created_at": "soon", "status": None, "conclusion": 3}.items():
            with self.subTest(field=field):
                self.forge.runs = [{**run, field: value}]
                self.refused("nonsense")

    def test_a_slow_answer_ends_in_time(self) -> None:
        def silent(_connection) -> None:
            time.sleep(1.5)

        def trickle(connection) -> None:
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n")
            for _ in range(20):
                connection.sendall(b" ")
                time.sleep(0.1)

        for slow in (silent, trickle):
            self.forge.instead = slow
            began = time.monotonic()
            self.refused("unreachable")
            self.assertLess(time.monotonic() - began, 1.4)

    def test_an_answer_cut_short_or_too_long_is_refused(self) -> None:
        self.forge.instead = lambda connection: connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n{")
        self.refused("nonsense")
        self.forge.instead = (200, {}, b" " * (9 * 1024 * 1024))
        self.assertIn("too long", str(self.refused("nonsense")))

    def test_how_github_refuses(self) -> None:
        for status, kind in ((404, "not_there"), (401, "refused"), (403, "unreachable"), (500, "unreachable"), (429, "limited")):
            with self.subTest(status=status):
                self.forge.instead = (status, {}, b'{"message": "ghp_abc said <b>no</b>"}')
                self.assertNotIn("said", str(self.refused(kind)))
        self.github = self.reader("ghp_abc")
        self.forge.instead = (403, {}, b"{}")
        self.refused("refused")

    def test_the_limit_github_says_is_kept(self) -> None:
        reset = START + timedelta(minutes=20)
        self.forge.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(reset.timestamp()))}
        self.github.pushed_runs("main")
        self.assertEqual(self.github.closed_until, reset)
        self.forge.instead = (403, {}, b"{}")
        self.assertEqual(self.refused("limited").not_before, reset)
        self.forge.headers = {"Retry-After": "90"}
        self.assertEqual(self.refused("limited").not_before, START + timedelta(seconds=90))
        # A moment far away is not believed.
        self.forge.headers = {"Retry-After": "99999999"}
        self.assertEqual(self.refused("limited").not_before, START + timedelta(hours=2))


def a_run(number: int, word: str | None, workflow: str = "ci") -> CiRun:
    return CiRun(number, COMMIT, workflow, workflow, "", word is not None, word or "", datetime.now(timezone.utc))


class JudgeTests(unittest.TestCase):
    def verdict(self, *runs: CiRun, minutes: float = 5, all_listed: bool = True) -> str | None:
        found = judge(runs, age=timedelta(minutes=minutes), all_listed=all_listed)
        return found.state if found else None

    def test_only_a_success_is_a_pass(self) -> None:
        self.assertEqual(self.verdict(a_run(1, "success")), "passed")
        self.assertEqual(self.verdict(a_run(1, "success"), a_run(2, "skipped", "docs")), "passed")
        for word in ("cancelled", "skipped", "neutral", "stale", "action_required", "no word", "a new word"):
            with self.subTest(word=word):
                self.assertEqual(self.verdict(a_run(1, word)), "none")
        self.assertEqual(self.verdict(a_run(1, "success"), a_run(2, "cancelled", "docs")), "none")

    def test_one_failed_workflow_is_a_failure(self) -> None:
        for word in ("failure", "timed_out", "startup_failure"):
            self.assertEqual(self.verdict(a_run(1, "success"), a_run(2, word, "docs")), "failed")

    def test_the_last_run_of_each_workflow_counts(self) -> None:
        self.assertEqual(self.verdict(a_run(2, "success"), a_run(1, "failure")), "passed")

    def test_what_still_runs_is_waited_for_and_not_for_ever(self) -> None:
        self.assertIsNone(self.verdict(a_run(1, None)))
        self.assertIsNone(self.verdict(a_run(1, "failure"), a_run(2, None, "slow")))
        self.assertEqual(self.verdict(a_run(1, "failure"), a_run(2, None, "slow"), minutes=61), "failed")
        self.assertEqual(self.verdict(a_run(1, None), minutes=60 * 24), "none")

    def test_no_run_is_no_result_once_one_would_have_started(self) -> None:
        self.assertIsNone(self.verdict())
        self.assertEqual(self.verdict(minutes=30), "none")
        self.assertIsNone(self.verdict(minutes=30, all_listed=False))

    def test_it_is_asked_less_often_the_longer_it_takes_and_without_a_token(self) -> None:
        ages = [timedelta(minutes=minutes) for minutes in (1, 45, 600)]
        without = [look_again_after(age, with_token=False) for age in ages]
        self.assertEqual(without, sorted(without))
        self.assertTrue(all(look_again_after(age, with_token=True) <= wait for age, wait in zip(ages, without)))

    def test_names_are_listed_in_quotes(self) -> None:
        jobs = [CiJob(name, "") for name in ("a", "b", "c", "d", "e")]
        self.assertEqual(names_of(jobs[:1]), '"a"')
        self.assertEqual(names_of(jobs[:2]), '"a" and "b"')
        self.assertEqual(names_of(jobs), '"a", "b", "c" and 2 more')
        self.assertEqual(outside_text("  a\r\n\tb\u200b "), "a b")
