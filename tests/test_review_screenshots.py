"""The screenshot script reaches the network the way a review sandbox allows."""

from __future__ import annotations

import argparse
import importlib.util
import os
import unittest
from pathlib import Path
from unittest import mock

from foreman.mutations import people
from foreman.store import ForemanStore

_SPEC = importlib.util.spec_from_file_location(
    "review_screenshots", Path(__file__).resolve().parent.parent / "scripts" / "review_screenshots.py"
)
review_screenshots = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(review_screenshots)  # type: ignore[union-attr]

PROXY_NAMES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")


class BrowserProxyTests(unittest.TestCase):
    def test_the_browser_uses_the_sandboxs_proxy_and_reaches_the_dashboard_directly(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in PROXY_NAMES}
        env["HTTPS_PROXY"] = "http://localhost:3128"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                review_screenshots.browser_proxy(),
                {"server": "http://localhost:3128", "bypass": "127.0.0.1,localhost"},
            )

    def test_a_login_in_the_proxys_address_is_given_apart(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in PROXY_NAMES}
        env["HTTPS_PROXY"] = "http://srt.abc:s%3Acret@127.0.0.1:3128"
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                review_screenshots.browser_proxy(),
                {
                    "server": "http://127.0.0.1:3128",
                    "bypass": "127.0.0.1,localhost",
                    "username": "srt.abc",
                    "password": "s:cret",
                },
            )

    def test_without_a_proxy_the_browser_goes_direct(self) -> None:
        env = {k: v for k, v in os.environ.items() if k not in PROXY_NAMES}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertIsNone(review_screenshots.browser_proxy())


class WidthsTests(unittest.TestCase):
    def test_the_widths_are_read_once_each_in_the_order_they_are_said(self) -> None:
        self.assertEqual(review_screenshots.parse_widths("390,1024,390,1920"), (390, 1024, 1920))

    def test_what_is_no_width_of_a_window_is_refused(self) -> None:
        for text in ("", "wide", "390,", "390;1440", "0", "100000"):
            with self.subTest(text=text), self.assertRaises(argparse.ArgumentTypeError):
                review_screenshots.parse_widths(text)


class AgentStepTests(unittest.TestCase):
    def test_the_commands_it_starts_may_open_the_copy_inside_an_agents_step(self) -> None:
        """The command line opens only the step's own server there (FOR-320): the copy is named as it."""

        copy = "postgresql://review:pw@h/copy"
        with mock.patch.object(review_screenshots.subprocess, "run") as run, \
                mock.patch.object(review_screenshots.sys, "stderr"):
            run.return_value = mock.Mock(returncode=1, stderr="stop here", stdout="")
            review_screenshots.serve_and_shoot(Path("/nowhere"), Path("/nowhere"), copy, [])
        env = run.call_args.kwargs["env"]
        self.assertEqual(env["FOREMAN_DATABASE_URL"], copy)
        self.assertEqual(env["FOREMAN_TEST_POSTGRES_URL"], copy)


def test_a_second_run_on_the_same_copy_signs_the_same_person_in(postgres_server) -> None:
    """A review sandbox's copy outlives a run (FOR-F299, FOR-F332): the person of the first is still there."""

    name, address = postgres_server.new_database(migrated=True)
    try:
        cookies = [review_screenshots.preview_session(address) for _ in range(3)]
        with ForemanStore(address) as store:
            assert [person.login for person in store.list_people()] == ["review"]
            signed_in = people.person_of_session(store, cookies[-1].partition("=")[2])
        assert signed_in is not None and signed_in.is_administrator
        assert len(set(cookies)) == 3
    finally:
        postgres_server.drop(name)


if __name__ == "__main__":
    unittest.main()
