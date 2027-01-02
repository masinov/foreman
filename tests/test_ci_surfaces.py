"""Where a person sees what CI said of the default branch, and puts a failure aside (ADR ci-on-the-default-branch)."""

from __future__ import annotations

import asyncio
import io
import json
import os
import unittest.mock
from contextlib import redirect_stderr, redirect_stdout
from typing import Any

import httpx

from ci_support import CiCase
from foreman.cli.parser import main
from foreman.cli.projects import _handle_config_remote
from foreman.cli.ci import handle_ci_show
from foreman.domain.settings import ProjectSettings, SettingsError
from foreman.manager.proposals import MANAGER_SESSION_ENV
from foreman.mutations import MutationError, Mutations, NotAllowed
from foreman.services import Services
from sign_in_support import signed_in_dashboard_app
from test_task_responsible import _person


class SurfaceCase(CiCase):
    def setUp(self) -> None:
        super().setUp()
        self.ada = Mutations(self.store, via="cli", actor="ada", now=self.clock)
        self.services = Services(self.store, now_factory=self.clock)

    def failed(self, title: str | None = "Add a cart", *jobs: str) -> str:
        """A pushed commit CI failed on, read and told."""

        commit = self.push(title)
        self.forge.ran(commit, "failure", failed=jobs or ("tests",))
        self.look(minutes=1)
        self.look(minutes=2)
        return commit

    def passed(self) -> str:
        commit = self.push()
        self.forge.ran(commit, "success")
        self.look(minutes=1)
        self.look(minutes=2)
        return commit

    def waits(self, **where: Any) -> list[dict[str, Any]]:
        items = self.services.workspace.list_needs_you(**where)["items"]
        return [item for item in items if item["kind"] == "ci_failed"]

    def ci(self) -> dict[str, Any]:
        """What the project's page is given; its settings must say the same."""

        said = self.services.default_branch.get_default_branch("shop")["ci"]
        self.assertEqual(self.services.projects.get_project_settings("shop")["ci"], said)
        return said

    def run_cli(self, *args: str, **environ: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with unittest.mock.patch.dict(os.environ, environ), redirect_stdout(out), redirect_stderr(err):
            status = main([*args, "--db", self.address])
        return status, out.getvalue(), err.getvalue()


class NeedsYouTests(SurfaceCase):
    def test_a_failure_stands_in_the_project_s_needs_you_until_ci_passes(self) -> None:
        first = self.failed("Add a cart", "tests", "docs")
        item = self.waits(project_id="shop")[0]
        self.assertEqual((item["project_name"], item["task_id"], item["sprint_id"], item["count"]), ("Shop", None, "", 1))
        self.assertEqual(
            (item["ci"]["commit"], [task["title"] for task in item["ci"]["tasks"]], [job["name"] for job in item["ci"]["jobs"]]),
            (first, ["Add a cart"], ["tests", "docs"]),
        )
        self.assertIsNone(item["ci"]["red_since"])
        second = self.failed("Add a till")
        item = self.waits()[0]
        self.assertEqual((item["ci"]["commit"], item["ci"]["red_since"], item["count"]), (second, first, 2))
        # One line of the project's, counted as any other; the other is its finished sprint.
        self.assertEqual(self.services.workspace.get_workspace()["projects"][0]["needs_you"], 2)
        self.assertEqual(self.waits(sprint_id="shop-s1"), [])
        self.passed()
        self.assertEqual(self.waits(), [])

    def test_a_person_puts_it_aside_and_a_later_failure_waits_again(self) -> None:
        commit = self.failed()
        aside = self.ada.put_ci_aside(self.project, commit=commit, reason="The runner is down.")
        self.assertEqual([item.commit for item in aside], [commit])
        self.assertEqual(self.waits(), [])
        record = self.store.get_ci_commit("shop", commit)
        self.assertEqual((record.state, record.aside_by, record.aside_reason), ("failed", "ada", "The runner is down."))
        later = self.failed()
        self.assertEqual(self.waits()[0]["ci"]["commit"], later)
        self.assertEqual(len(self.inbox.texts), 2)

    def test_putting_aside_is_up_to_the_commit_the_person_saw(self) -> None:
        seen = self.failed()
        unseen = self.failed()
        self.ada.put_ci_aside(self.project, commit=seen)
        self.assertEqual(self.waits()[0]["ci"]["commit"], unseen)
        for commit, why in ((seen, "ended or put aside already"), ("f" * 40, "ended or put aside already")):
            with self.assertRaisesRegex(MutationError, why):
                self.ada.put_ci_aside(self.project, commit=commit)
        self.ada.put_ci_aside(self.project)
        with self.assertRaisesRegex(MutationError, "No failure of CI waits"):
            self.ada.put_ci_aside(self.project)

    def test_only_a_person_of_the_project_puts_it_aside(self) -> None:
        self.failed()
        for who in ({"role": "manager"}, {"role": "developer", "actor": "agent:developer"}, {"proposal_id": "p-1"}):
            with self.subTest(who=who), self.assertRaisesRegex(MutationError, "Only a person"):
                Mutations(self.store, via="cli", **who).put_ci_aside(self.project)
        eve = _person(self.store, "eve")
        with self.assertRaises(NotAllowed):
            Mutations(self.store, via="dashboard", person=eve).put_ci_aside(self.project)
        self.assertEqual(len(self.waits()), 1)

    def test_switched_off_nothing_of_it_waits(self) -> None:
        self.failed()
        self.change(read_ci=False)
        self.assertEqual(self.waits(), [])
        self.assertEqual(self.ci()["state"], "not_read")


class SaidTests(SurfaceCase):
    """What is said of CI, and that what is not known is never called passing."""

    def test_passing_is_said_of_the_very_commit_the_remote_has(self) -> None:
        commit = self.passed()
        self.assertEqual((self.ci()["state"], self.ci()["words"]), ("passed", f"CI passed on main at {commit[:7]}."))
        newer = self.push()  # not read yet: the engine may not even run
        self.assertEqual(self.ci()["state"], "waiting")
        self.assertIn(f"not known yet for {newer[:7]}", self.ci()["words"])

    def test_each_reason_it_is_not_read_is_said_and_is_never_a_pass(self) -> None:
        self.passed()
        repo = self.root / "shop"

        def off() -> None:
            self.change(read_ci=False)

        def gitlab() -> None:
            self.change(read_ci=True)
            self.git(repo, "remote", "set-url", "origin", "https://olga:glpat-secret@gitlab.com/olga/shop.git")

        def no_remote() -> None:
            self.git(repo, "remote", "remove", "origin")

        def no_such_remote() -> None:
            self.change(merge_push_remote="forge")

        def another_repository() -> None:
            self.change(merge_push_remote="")
            self.git(repo, "remote", "add", "origin", "https://github.com/olga/other.git")

        for change, words, state in (
            (off, "CI of main is not read: it is switched off for this project.", "not_read"),
            (gitlab, "CI of main is not read: its remote is at gitlab.com, and Foreman reads CI at github.com only.", "not_read"),
            (no_remote, "CI of main is not read: the repository has no remote.", "not_read"),
            (no_such_remote, "CI of main is not read: the repository has no remote named forge.", "not_read"),
            (another_repository, "CI of main is not known: nothing was pushed to origin yet.", "waiting"),
        ):
            with self.subTest(change=change.__name__):
                change()
                said = self.ci()
                self.assertEqual((said["words"], said["state"]), (words, state))
                _, out, _ = self.run_cli("config", "shop")
                self.assertIn(f"CI: {words}", out.splitlines())
                self.assertNotIn("passed", out)
                self.assertNotIn("secret", out + json.dumps(said))

    def test_a_private_repository_without_a_token_is_said_to_be_not_read(self) -> None:
        commit = self.push()
        self.forge.instead = (404, {}, b"{}")
        self.look()
        said = self.ci()
        self.assertEqual((said["state"], said["reads"], said["commit"]["commit"]), ("not_read", True, commit))
        self.assertIn("A private repository is read with a token (the setting ci_token_env)", said["words"])
        _, out, _ = self.run_cli("config", "shop")
        self.assertIn(f"CI: {said['words']}", out)
        self.assertIn("CI is read at github.com/olga/shop, without a token; last read: never", out)

    def test_a_cancelled_run_is_no_result_and_a_failure_names_the_jobs(self) -> None:
        commit = self.push()
        self.forge.ran(commit, "cancelled")
        self.look()
        self.assertEqual((self.ci()["state"], "CI gave no result" in self.ci()["words"]), ("none", True))
        commit = self.failed(None, "tests", "docs")
        self.assertEqual(self.ci()["words"], f'CI failed on main at {commit[:7]}: "tests" and "docs".')


class CommandLineTests(SurfaceCase):
    def test_show_lists_the_commits_and_aside_puts_the_failure_aside(self) -> None:
        commit = self.failed("Add a cart", "tests (3.12)")
        status, out, err = self.run_cli("ci", "show", "shop")
        self.assertEqual((status, err), (0, ""))
        self.assertIn(f'CI: CI failed on main at {commit[:7]}: "tests (3.12)".', out)
        self.assertIn("Waiting for a person: 1. Put aside: `foreman ci aside shop`", out)
        self.assertIn(f'| failed | "tests (3.12)" | merged with {self.key_of(commit)}', out)
        self.assertIn("    https://github.com/olga/shop/actions/runs/1000/job/10000", out)
        status, out, _ = self.run_cli("ci", "aside", "shop", "--reason", "Known.", "--json")
        self.assertEqual((status, json.loads(out)["waiting"], json.loads(out)["commits"][0]["aside_reason"]), (0, [], "Known."))
        status, _, err = self.run_cli("ci", "aside", "shop")
        self.assertEqual((status, err.strip()), (1, "No failure of CI waits for a person in this project."))
        green = self.passed()
        _, out, _ = self.run_cli("ci", "show", "shop")
        self.assertIn(f"CI: CI passed on main at {green[:7]}.", out)
        self.assertIn(f"passed again at {green[:12]}", out)

    def test_the_manager_reads_it_and_puts_nothing_aside(self) -> None:
        self.failed()
        session = {MANAGER_SESSION_ENV: "shop"}
        self.assertEqual(self.run_cli("ci", "show", "shop", **session)[0], 0)
        status, _, err = self.run_cli("ci", "aside", "shop", **session)
        self.assertEqual(status, 1)
        self.assertIn("refused", err)
        self.assertEqual(len(self.waits()), 1)

    def test_the_token_s_name_is_set_at_the_terminal_and_a_token_pasted_there_is_refused_unsaid(self) -> None:
        self.assertEqual(self.run_cli("config", "shop", "--set", "ci_token_env=SHOP_FORGE_TOKEN")[0], 0)
        _, out, _ = self.run_cli("config", "shop")
        self.assertIn("with the token in SHOP_FORGE_TOKEN", out)
        for pasted in ("ghp_0123456789abcdefghijABCDEFGHIJ012345", "github_pat_11ABCDE_xyz", "0123456789abcdef" * 3, "a token"):
            with self.subTest(pasted=pasted):
                status, out, err = self.run_cli("config", "shop", "--set", f"ci_token_env={pasted}")
                self.assertEqual(status, 1)
                self.assertNotIn(pasted, out + err)
                with self.assertRaises(SettingsError):
                    ProjectSettings.from_raw({"ci_token_env": pasted})
        with self.assertRaisesRegex(SettingsError, "never sent to a forge"):
            ProjectSettings.from_raw({"ci_token_env": "FOREMAN_DB"})
        self.assertEqual(self.store.get_project("shop").settings["ci_token_env"], "SHOP_FORGE_TOKEN")
        self.assertEqual(self.run_cli("config", "shop", "--set", "ci_token_env=")[0], 0)
        self.assertIn("without a token", self.run_cli("config", "shop")[1])
        self.assertEqual(self.run_cli("config", "shop", "--set", "read_ci=false")[0], 0)
        self.assertIn("it is switched off", self.ci()["words"])

    def test_from_another_machine_the_same_is_said(self) -> None:
        self.failed()
        payload = {"/projects/shop/ci": self.services.ci.read("shop")}
        settings = self.services.projects.get_project_settings("shop")
        payload |= {"/projects/shop/settings": settings, "/projects/shop/policy": {}, "/projects/shop": {"id": "shop", "name": "Shop"}}
        client = unittest.mock.Mock(server="https://foreman.example", get=lambda path, *_: payload[path])
        args = unittest.mock.Mock(project_id="shop", limit=5, as_json=False, config_set=None)
        out = io.StringIO()
        with redirect_stdout(out), unittest.mock.patch("foreman.cli.ci.resolve_api_client", return_value=client):
            self.assertEqual(handle_ci_show(args), 0)
            self.assertEqual(_handle_config_remote(args, client), 0)
        self.assertEqual(out.getvalue().count(f"CI: {settings['ci']['words']}"), 2)


class ApiTests(SurfaceCase):
    def setUp(self) -> None:
        super().setUp()
        self.app = signed_in_dashboard_app(self.address)

    def call(self, method: str, path: str, **options: Any) -> httpx.Response:
        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                return await client.request(method, f"/api/v1{path}", **options)

        return asyncio.run(send())

    def test_it_is_read_and_put_aside_by_the_signed_in_person(self) -> None:
        commit = self.failed()
        body = self.call("GET", "/projects/shop/ci").json()
        self.assertEqual((body["state"], [item["commit"] for item in body["waiting"]]), ("failed", [commit]))
        self.assertEqual(self.call("GET", "/projects/shop/default-branch").json()["ci"]["state"], "failed")
        answer = self.call("POST", "/projects/shop/ci/aside", json={"commit": commit, "reason": "Known."})
        self.assertEqual((answer.status_code, answer.json()["waiting"]), (200, []))
        self.assertEqual(answer.json()["commits"][0]["aside_by"], "tester")
        again = self.call("POST", "/projects/shop/ci/aside", json={"commit": commit})
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self.call("GET", "/projects/nothing/ci").status_code, 404)

    def test_the_activity_has_the_failure_the_person_and_the_pass(self) -> None:
        failed = self.failed()
        self.ada.put_ci_aside(self.project, reason="Known.")
        again = self.failed("Add a till")
        green = self.passed()
        rows = self.call("GET", "/projects/shop/activity?part=tasks&limit=50").json()["items"]
        said = [(row["kind"], row["commit_sha"], row["actor"], row["task_title"]) for row in rows if row["source"] == "ci"]
        self.assertEqual(
            said,
            [
                ("ci.passed_again", green, "foreman", None),
                ("ci.failed", again, "foreman", "Add a till"),
                ("ci.put_aside", failed, "ada", None),
                ("ci.failed", failed, "foreman", "Add a cart"),
            ],
        )
        self.assertEqual([row["detail"] for row in rows if row["kind"] == "ci.failed"], ['"tests"', '"tests"'])

    def test_the_dashboard_switches_it_off_and_does_not_name_a_token(self) -> None:
        answer = self.call("PATCH", "/projects/shop/settings", json={"settings": {"ci_token_env": "HOME"}})
        self.assertEqual(answer.status_code, 403)
        answer = self.call("PATCH", "/projects/shop/settings", json={"settings": {"read_ci": False}})
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(self.ci()["state"], "not_read")
