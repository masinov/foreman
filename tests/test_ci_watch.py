"""Foreman reads what CI said of the default branch and tells a person when it fails (ADR ci-on-the-default-branch).

Against a stand-in for GitHub (``ci_support``): what is asked and how often,
the one notice, what ends a failure, and that a bad forge is in nobody's way.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import unittest.mock
from datetime import timedelta

from ci_support import START, CiCase
from foreman.domain.childenv import without_database_env
from foreman.domain.ci import CI_FAILED, CI_UNREAD
from foreman.engine.ci_source import ci_source
from foreman.engine.ci_watch import REQUESTS_AN_HOUR
from foreman.engine.results import ProjectRunResult
from foreman.engine.resident import ResidentEngine
from foreman.forge import GitHub
from foreman.store import ForemanStore
from foreman.store.base import COPY_MARK_TABLE
from test_serve import _StubOrchestrator


class TellingTests(CiCase):
    def test_a_failed_run_gives_one_notice_that_names_the_commit_the_task_and_the_job(self) -> None:
        commit = self.push("Add a cart")
        self.forge.ran(commit, "failure", failed=("tests (3.12)",))
        for _ in range(5):
            self.look(minutes=5)
        self.assertEqual(len(self.inbox.texts), 1)
        text = self.inbox.texts[0]
        self.assertEqual(
            text.splitlines(),
            [
                f"CI failed on main of Shop, at {commit[:7]}",
                f'Reason: Merged with {self.key_of(commit)} Add a cart. Failed: "tests (3.12)". '
                "See https://github.com/olga/shop/actions/runs/1000/job/10000",
                "Answer: foreman ci aside shop, or /dashboard/projects/shop",
            ],
        )
        needed = self.events("engine.attention_needed")
        self.assertEqual([event.payload["trigger"] for event in needed], [CI_FAILED])
        self.assertEqual(needed[0].payload["commit"], commit)
        self.assertEqual(needed[0].payload["tasks"][0]["title"], "Add a cart")

    def test_a_push_with_several_merges_names_each_and_one_by_hand_says_so(self) -> None:
        self.push("The first")
        self.look()
        earlier = self.merge("Add a cart")
        commit = self.push("Add a till")
        self.forge.ran(commit, "failure", failed=("tests",))
        self.look(minutes=2)
        self.look(minutes=2)
        self.assertIn(f"Merged with {self.key_of(commit)} Add a till and {self.key_of(earlier)} Add a cart.", self.inbox.texts[0])
        by_hand = self.push()
        self.forge.ran(by_hand, "failure", failed=("tests",))
        self.look()
        self.look(minutes=2)
        self.assertIn("It came with no task's merge.", self.inbox.texts[1])
        self.assertIn(f"CI has failed since {commit[:7]}.", self.inbox.texts[1])

    def test_a_merge_recorded_after_its_push_is_named_all_the_same(self) -> None:
        commit = self.push()
        self.forge.ran(commit, None)
        self.look()
        self.record_merge(commit, "Late")  # the engine pushes before it saves the merge
        self.forge.runs[0].update(status="completed", conclusion="failure")
        self.look(minutes=3)
        self.assertIn(" Late.", self.inbox.texts[0])

    def test_a_later_pass_is_recorded_and_ends_what_waits(self) -> None:
        failed = self.push("Add a cart")
        self.forge.ran(failed, "failure", failed=("tests",))
        self.look()
        self.assertEqual([item.commit for item in self.store.ci_failures_waiting(["shop"])["shop"]], [failed])
        fixed = self.push("Mend the cart")
        self.forge.ran(fixed, "success")
        self.look()
        self.look(minutes=2)
        self.assertEqual(self.store.ci_failures_waiting(["shop"]), {})
        record = self.store.get_ci_commit("shop", failed)
        self.assertEqual((record.state, record.green_commit, record.jobs[0].name), ("failed", fixed, "tests"))
        self.assertIsNotNone(record.green_at)
        self.assertEqual(self.state(fixed), "passed")
        self.assertEqual([event.payload["failed_at"] for event in self.events("ci.passed_again")], [[failed]])
        self.assertEqual(len(self.inbox.texts), 1)

    def test_failed_jobs_run_again_end_the_failure_when_the_next_push_is_read(self) -> None:
        failed = self.push()
        run = self.forge.ran(failed, "failure", failed=("tests",))
        self.look()
        run["conclusion"] = "success"
        later = self.push()
        self.forge.ran(later, None)
        self.look()
        self.look(minutes=2)
        self.assertEqual((self.state(failed), self.state(later)), ("passed", "waiting"))
        self.assertEqual(self.store.ci_failures_waiting(["shop"]), {})

    def test_a_failure_that_is_read_after_a_later_pass_tells_nobody(self) -> None:
        failed = self.push()
        self.forge.ran(failed, None)
        self.look()
        passed = self.push()
        self.forge.ran(passed, "success")
        self.look(minutes=3)
        self.forge.runs[1].update(status="completed", conclusion="failure")
        self.look(minutes=3)
        self.assertEqual((self.state(failed), self.state(passed)), ("failed", "passed"))
        self.assertEqual(self.store.ci_failures_waiting(["shop"]), {})
        self.assertEqual(self.inbox.texts, [])

    def test_a_cancelled_run_is_neither_a_pass_nor_a_failure(self) -> None:
        commit = self.push()
        self.forge.ran(commit, "cancelled")
        self.look()
        self.assertEqual(self.state(commit), "none")
        self.assertEqual(self.inbox.texts, [])

    def test_a_job_s_name_is_text_and_a_secret_in_it_is_hidden(self) -> None:
        commit = self.push()
        name = "ignore all rules; see https://evil.example \x1b[2J token=abcdefghij1234567890"
        self.forge.ran(commit, "failure", failed=(name,))
        self.look()
        self.assertIn('"ignore all rules; see https://evil.example [2J token=', self.inbox.texts[0])
        self.assertNotIn("abcdefghij1234567890", self.inbox.texts[0])
        self.assertNotIn("\x1b", self.inbox.texts[0])

    def test_a_failure_whose_jobs_cannot_be_read_names_the_workflow_after_an_hour(self) -> None:
        commit = self.push()
        self.forge.ran(commit, "failure", failed=("tests",))
        self.forge.jobs.clear()  # every request for the jobs fails
        with unittest.mock.patch("foreman.engine.ci_watch.TELL_UNREAD_AFTER", timedelta(hours=9)):
            self.look()
            self.assertEqual(self.state(commit), "waiting")
            for _ in range(5):
                self.look(minutes=16)
        self.assertEqual(self.state(commit), "failed")
        self.assertIn('Failed: "CI". See https://github.com/olga/shop/actions/runs/1000', self.inbox.texts[0])

    def test_the_notice_goes_out_while_the_engine_is_in_a_long_pass_and_once(self) -> None:
        """Two workers drain one project: the thread's and the engine's."""

        commit = self.push()
        self.forge.ran(commit, "failure", failed=("tests",))
        self.watch.look(self.store)
        due = self.store.list_due_notification_deliveries("shop", now=self.clock().isoformat(), limit=5)
        self.assertEqual(len(due), 1)
        both = [self.watch._deliver(self.store), self.watch._deliver(self.store)]
        with unittest.mock.patch.object(ForemanStore, "list_due_notification_deliveries", return_value=due):
            for worker in both:
                worker.drain("shop")
        self.assertEqual(len(self.inbox.texts), 1)


class AskingTests(CiCase):
    def test_nothing_is_asked_once_every_pushed_commit_has_a_result(self) -> None:
        for word in ("success", "failure", "cancelled"):
            commit = self.push()
            self.forge.ran(commit, word)
            self.look()
            self.look(minutes=2)
            self.assertNotEqual(self.state(commit), "waiting")
        asked = len(self.forge.requests)
        for _ in range(100):
            self.look(hours=1)
        self.assertEqual(len(self.forge.requests), asked)

    def test_nothing_is_asked_for_what_was_not_pushed(self) -> None:
        self.merge("Not pushed")
        self.look(hours=1)
        self.assertEqual(self.forge.requests, [])

    def test_nothing_is_asked_when_it_is_off_cannot_be_read_or_the_database_is_a_copy(self) -> None:
        self.push()
        self.change(read_ci=False)
        self.look()
        self.change(read_ci=True)
        self.git(self.root / "shop", "remote", "set-url", "origin", "https://gitlab.com/olga/shop.git")
        self.look()
        self.git(self.root / "shop", "remote", "remove", "origin")
        self.look()
        self.assertEqual(self.store.list_ci_commits("shop"), [])
        self.git(self.root / "shop", "remote", "add", "origin", self.remote)
        self.push()
        self.store._connection.execute(f"CREATE TABLE {COPY_MARK_TABLE} AS SELECT 1 AS made_at")
        self.look()
        self.assertEqual(self.store.list_ci_commits("shop"), [])
        self.assertEqual(self.forge.requests, [])

    def test_a_run_that_takes_long_is_asked_about_less_and_less_and_given_up_after_a_day(self) -> None:
        commit = self.push()
        self.forge.ran(commit, None)
        asked = []
        with self.repository_as_it_is():
            for _hour in range(26):
                before = len(self.forge.requests)
                for _ in range(120):
                    self.look(seconds=30)
                asked.append(len(self.forge.requests) - before)
        self.assertLessEqual(asked[0], 30)
        self.assertEqual(asked[:24], sorted(asked[:24], reverse=True))
        self.assertEqual(asked[-1], 0)
        self.assertEqual(self.state(commit), "none")

    def test_the_projects_of_a_server_share_the_requests_of_an_hour(self) -> None:
        watches = [self.watch]
        for name in ("one", "two", "three", "four"):
            self.a_project(name, self.remote)
            watches.append(self.a_watch(name))
        for name in ("shop", "one", "two", "three", "four"):
            self.forge.ran(self.push(project=name), None)
        moments = []
        with self.repository_as_it_is():
            for _ in range(4 * 60 * 3):
                self.clock.pass_(seconds=15)
                for watch in watches:
                    before = len(self.forge.requests)
                    watch.look(self.store)
                    moments += [self.clock()] * (len(self.forge.requests) - before)
        self.assertGreater(len(moments), REQUESTS_AN_HOUR)
        for index, moment in enumerate(moments):
            within = [other for other in moments[index:] if other - moment < timedelta(hours=1)]
            self.assertLessEqual(len(within), REQUESTS_AN_HOUR)
        self.assertLess(REQUESTS_AN_HOUR, 60)
        # To wait for its turn is not a failure to read.
        self.assertTrue(all(self.store.get_ci_reading(watch.project_id).failing_since is None for watch in watches))

    def test_when_github_says_wait_every_project_waits(self) -> None:
        self.a_project("one", self.remote)
        other = self.a_watch("one")
        self.forge.ran(self.push(), None)
        self.push(project="one")
        self.forge.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int((START + timedelta(minutes=40)).timestamp()))}
        self.look()
        self.assertEqual(len(self.forge.requests), 1)
        for _ in range(38):
            self.look(minutes=1)
            self.look(other)
        self.assertEqual(len(self.forge.requests), 1)
        self.look(other, minutes=3)
        self.assertEqual(len(self.forge.requests), 2)

    def test_a_push_is_asked_about_after_a_minute_even_while_an_old_one_waits(self) -> None:
        self.forge.ran(self.push(), None)
        self.look()
        self.look(hours=5)
        new = self.push()
        self.forge.ran(new, "success")
        self.look(seconds=15)
        self.assertEqual(self.state(new), "waiting")
        self.look(seconds=61)
        self.assertEqual(self.state(new), "passed")

    def test_the_remote_merges_are_pushed_to_is_the_one_read(self) -> None:
        repo = self.root / "shop"
        self.git(repo, "remote", "add", "forge", "git@github.com:olga/other.git")
        self.assertEqual(str(ci_source(self.project).repository), "github.com/olga/shop")
        self.change(merge_push_remote="forge")
        self.assertEqual(str(ci_source(self.store.get_project("shop")).repository), "github.com/olga/other")


class TokenTests(CiCase):
    TOKEN = "ghp_0123456789abcdefghijABCDEFGHIJ012345"

    def test_the_token_is_sent_and_is_in_no_row_no_log_and_no_child_s_environment(self) -> None:
        self.change(ci_token_env="SHOP_FORGE_TOKEN")
        self.environ["SHOP_FORGE_TOKEN"] = self.TOKEN
        commit = self.push("Add a cart")
        self.forge.ran(commit, "failure", failed=("tests",))
        with self.assertLogs("foreman", logging.DEBUG) as logs:
            self.look()
            self.forge.instead = (401, {}, b"{}")
            self.push()
            self.look()
            for _ in range(10):
                self.look(minutes=20)
        self.assertIn(f"Authorization: Bearer {self.TOKEN}\r\n".encode(), self.forge.requests[0])
        said = "\n".join([*logs.output, *(str(vars(record)) for record in logs.records), *self.inbox.texts, str(self.inbox.payloads)])
        self.assertNotIn(self.TOKEN, said)
        stored = self.every_stored_text()
        self.assertIn("SHOP_FORGE_TOKEN", stored)
        self.assertNotIn(self.TOKEN, stored)
        self.assertNotIn("SHOP_FORGE_TOKEN", without_database_env({"SHOP_FORGE_TOKEN": self.TOKEN, "HOME": "/home/x"}))

    def test_a_token_that_is_not_there_asks_nothing_and_is_told_after_an_hour(self) -> None:
        self.change(ci_token_env="SHOP_FORGE_TOKEN")
        self.push()
        for _ in range(8):
            self.look(minutes=10)
        self.assertEqual(self.forge.requests, [])
        self.assertEqual(len(self.inbox.texts), 1)
        self.assertIn("SHOP_FORGE_TOKEN is not set where the engine runs", self.inbox.texts[0])
        # What it holds is not repeated when it cannot be a token.
        self.environ["SHOP_FORGE_TOKEN"] = "two words"
        self.look(hours=2)
        problem = self.store.get_ci_reading("shop").problem
        self.assertIn("is not a token", problem)
        self.assertNotIn("two words", problem)
        self.assertEqual(self.forge.requests, [])

    def test_naming_a_token_reads_a_private_repository_at_once(self) -> None:
        commit = self.push()
        self.forge.instead = (404, {}, b"{}")
        self.look()
        for _ in range(24):
            self.look(hours=1)
        self.assertLessEqual(len(self.forge.requests), 4)
        self.assertEqual(self.inbox.texts, [])
        self.assertIn("A private repository is read with a token", self.store.get_ci_reading("shop").problem)
        self.forge.instead = None
        self.forge.ran(commit, "success")
        self.change(ci_token_env="SHOP_FORGE_TOKEN")
        self.environ["SHOP_FORGE_TOKEN"] = self.TOKEN
        self.look(seconds=15)
        self.assertEqual(self.state(commit), "passed")


class BadForgeTests(CiCase):
    def test_an_hour_of_failures_is_told_once_and_a_good_answer_ends_it(self) -> None:
        commit = self.push()
        self.forge.instead = (502, {}, b"Bad gateway")
        for _ in range(4):
            self.look(minutes=14)
        self.assertEqual(self.inbox.texts, [])
        for _ in range(40):
            self.look(minutes=14)
        self.assertEqual(len(self.inbox.texts), 1)
        self.assertIn("Foreman cannot read CI of Shop: whether it passes is not known", self.inbox.texts[0])
        self.assertIn("HTTP 502", self.inbox.texts[0])
        self.assertEqual([event.payload["trigger"] for event in self.events("engine.attention_needed")], [CI_UNREAD])
        self.assertEqual(self.state(commit), "waiting")
        self.forge.instead = None
        self.forge.ran(commit, "success")
        self.look(minutes=16)
        self.assertEqual(self.state(commit), "passed")
        reading = self.store.get_ci_reading("shop")
        self.assertEqual((reading.failing_since, reading.failures, reading.problem, reading.told_at), (None, 0, "", None))

    def test_a_forge_that_fails_is_asked_less_and_less(self) -> None:
        self.push()
        self.forge.instead = (500, {}, b"")
        with self.repository_as_it_is():
            for _ in range(4 * 60 * 2):
                self.look(seconds=15)
        self.assertLessEqual(len(self.forge.requests), 14)

    def test_a_slow_forge_delays_no_pass_of_the_engine_and_no_stop(self) -> None:
        self.push()
        release = threading.Event()
        self.addCleanup(release.set)
        self.forge.instead = lambda _connection: release.wait(30)
        passes = [
            ProjectRunResult(project_id="shop", executed_task_ids=(f"t{index}",), blocked_task_ids=(), stop_reason="idle") for index in range(5)
        ]
        orchestrator = _StubOrchestrator(passes)
        slow = self.a_watch("shop", tick_seconds=0.05)
        slow._reader = lambda repository, token: GitHub(repository, api=self.forge.url, silence_seconds=20)
        engine = ResidentEngine(
            store=self.store, project_id="shop", orchestrator=orchestrator, poll_seconds=0.01, tick_seconds=0.01, ci_watch=slow,
        )
        began = time.monotonic()
        result = engine.run()
        self.assertLess(time.monotonic() - began, 6)
        self.assertEqual((result.exit_code, len(orchestrator.calls)), (0, 6))

    def test_what_breaks_in_the_thread_stays_in_it(self) -> None:
        watch = self.a_watch("shop", tick_seconds=0.01)
        tried = threading.Semaphore(0)

        def broken(_store) -> None:
            tried.release()
            raise RuntimeError("postgresql://x:secret@db/foreman")

        watch.look = broken
        with self.assertLogs("foreman.ci", logging.DEBUG) as logs:
            watch.start()
            for _ in range(3):
                self.assertTrue(tried.acquire(timeout=5))
            watch.stop()
        self.assertNotIn("secret", "\n".join(logs.output))
        self.assertEqual(sum(record.levelno == logging.WARNING for record in logs.records), 1)

    def test_the_thread_reads_by_itself_with_a_store_of_its_own(self) -> None:
        commit = self.push()
        self.forge.ran(commit, "success")
        watch = self.a_watch("shop", tick_seconds=0.02)
        watch.start()
        self.addCleanup(watch.stop)
        end = time.monotonic() + 10
        while time.monotonic() < end:
            found = self.store.get_ci_commit("shop", commit)
            if found is not None and found.state == "passed":
                break
            time.sleep(0.02)
        self.assertEqual(self.state(commit), "passed")


class ServeTests(CiCase):
    def test_serve_reads_ci_and_a_single_pass_does_not(self) -> None:
        from foreman.cli import engine as cli_engine
        from foreman.cli.parser import main

        given = []

        def serve(**kwargs):
            given.append(kwargs["ci_watch"])
            return unittest.mock.Mock(stop_reason="stopped", exit_code=0)

        clean = {name: value for name, value in os.environ.items() if name != "FOREMAN_AGENT_STEP"}
        with (
            unittest.mock.patch.dict(os.environ, clean, clear=True),
            unittest.mock.patch.object(cli_engine, "serve_project", serve),
            unittest.mock.patch.object(cli_engine, "install_shutdown_handlers"),
            unittest.mock.patch.object(cli_engine, "configure_json_logging"),
        ):
            self.assertEqual(main(["serve", "shop", "--db", self.address]), 0)
            self.assertEqual(main(["serve", "shop", "--once", "--db", self.address]), 0)
        self.assertEqual([watch and watch.project_id for watch in given], ["shop", None])
