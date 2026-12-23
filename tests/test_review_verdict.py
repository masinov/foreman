"""The reviewer's verdict is a record per criterion (ADR-0041 section 2, ADR-0042)."""

from __future__ import annotations

from dataclasses import replace
import json
import unittest

from foreman.definitions.records import RECORD_PROBLEM_PREFIX
from foreman.definitions.roles import default_roles_dir, load_roles
from foreman.engine.output_contract import contract_retry_reason, read_completion, with_retry_instruction
from foreman.engine.results import AgentExecutionResult
from foreman.definitions.roles import APPROVE_NEEDS_RULES
from foreman.engine.step_facts import confirmed_commands
from foreman.engine.testing_commands import runs_tests
from foreman.engine.verdict import (
    VERDICT_PROBLEM_PREFIX,
    RanCommand,
    check_verdict,
    command_parts,
    command_was_run,
    criteria_items,
    exit_of_test,
    missing_criteria,
    ran_as_test,
)

REVIEWERS = ("code_reviewer", "security_reviewer", "triage_reviewer", "frontier_reviewer")


def basis(entry: dict) -> dict:
    """A criterion with the basis fields it must carry, empty unless it names them."""

    return {"ran": [], "read": [], "from_report": False, **entry}


#: The test command a verdict of these tests lists, and the review ran.
TESTS = "make test"


def verdict(criteria=None, findings=None, tests=None) -> str:
    """A verdict record of the code reviewer's.

    It lists ``TESTS`` as run, unless it has a serious finding (it lists none)
    or ``tests`` says otherwise; ``tests=False`` leaves the field out, for a
    reviewer whose record has none.
    """

    if criteria is None:
        criteria = [{"criterion": "It works", "status": "verified", "evidence": "tests/x.py:12", "read": ["tests/x.py"]}]
    serious = any(item.get("severity") in ("S1", "S2") for item in findings or [])
    if tests is None:
        tests = [] if serious else [{"command": TESTS, "result": "passed", "detail": "4 tests"}]
    payload = {"criteria": [basis(entry) for entry in criteria]}
    if tests is not False:
        payload["tests"] = tests
    payload["findings"] = findings or []
    return "```foreman-record\n" + json.dumps(payload) + "\n```"


def finding(severity: str, text: str = "Something.") -> dict[str, str]:
    return {"severity": severity, "finding": text}


class ShippedRolesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.roles = load_roles(default_roles_dir())

    def test_every_reviewer_declares_the_verdict_record_and_defines_the_severities(self) -> None:
        for role_id in REVIEWERS:
            with self.subTest(role_id):
                role = self.roles[role_id]
                record = role.completion.record
                assert record is not None
                self.assertEqual(record.kind, "review_verdict")
                fields = {f.name: f for f in record.fields}
                criteria, findings = fields["criteria"], fields["findings"]
                self.assertEqual([f.name for f in criteria.fields], ["criterion", "status", "evidence", "ran", "read", "from_report"])
                self.assertEqual(criteria.fields[1].choices, ("verified", "not_verified", "judgement"))
                self.assertEqual([f.name for f in findings.fields], ["severity", "finding"])
                self.assertEqual(findings.fields[0].choices, ("S1", "S2", "S3", "S4"))
                prompt = role.render_prompt({"developer_report": "r", "acceptance_criteria": "c"})
                for line in (
                    "- S1: broken, unsafe or data-losing.",
                    "- S2: an acceptance criterion not met.",
                    "- S3: should be fixed, but does not block.",
                    "- S4: a nit.",
                ):
                    self.assertIn(line, prompt)
                self.assertIn("```foreman-record", prompt)

    def test_no_shipped_role_prompt_mentions_a_judge_model(self) -> None:
        for role_id, role in self.roles.items():
            with self.subTest(role_id):
                self.assertNotIn("judge model", role.prompt_template.lower())


def with_needs(role, needs: str):
    """The role with its ``approve_needs`` set."""

    from dataclasses import replace

    output = replace(role.completion.output, approve_needs=needs)
    return replace(role, completion=replace(role.completion, output=output))


class BasisTests(unittest.TestCase):
    """How each criterion was verified, and what an approval needs of it (ADR-0041 section 2)."""

    def setUp(self) -> None:
        self.role = load_roles(default_roles_dir())["code_reviewer"]

    def approve(self, criteria, needs=None, commands=None, decision="APPROVE"):
        """Read an approval whose review ran ``commands`` and, beside them, its ``TESTS``."""

        role = with_needs(self.role, needs) if needs else self.role
        ran = None if commands is None else [*commands, TESTS]
        return read_completion(role, f"Looked.\n\n{verdict(criteria)}\n{decision}", commands=ran)

    def test_every_shipped_reviewer_asks_for_checked_and_carries_the_basis_fields(self) -> None:
        for role_id in REVIEWERS:
            with self.subTest(role_id):
                role = load_roles(default_roles_dir())[role_id]
                self.assertEqual(role.completion.output.approve_needs, "checked")
                entry = role.completion.record.fields[0]
                self.assertEqual(
                    [(f.name, f.type) for f in entry.fields[3:]],
                    [("ran", "text_list"), ("read", "text_list"), ("from_report", "bool")],
                )
                prompt = role.render_prompt({"developer_report": "r", "acceptance_criteria": "c"})
                for word in ("`ran`", "`read`", "`from_report`"):
                    self.assertIn(word, prompt)
                # The reviewer is told its own role's rule, not a list of all three.
                self.assertIn(APPROVE_NEEDS_RULES["checked"], prompt)
                self.assertNotIn("`stated`: your word", prompt)

    def test_a_command_the_review_did_not_run_disagrees_with_the_outcome(self) -> None:
        criteria = [
            {"criterion": "a", "status": "verified", "evidence": "e", "ran": ["pytest tests/test_a.py"]},
            {"criterion": "b", "status": "verified", "evidence": "e", "ran": ["pytest tests/test_x.py"]},
        ]
        recorded = ["cd /w && pytest   tests/test_a.py -q"]
        reading = self.approve(criteria, commands=recorded)
        self.assertEqual(reading.outcome, "error")
        self.assertTrue(reading.detail.startswith(VERDICT_PROBLEM_PREFIX))
        self.assertIn("criterion 2 cites `pytest tests/test_x.py`, which the review did not run", reading.detail)
        self.assertNotIn("criterion 1", reading.detail)
        # The record stays, and the correction is the verdict one.
        self.assertIsNotNone(reading.record)
        result = AgentExecutionResult(outcome=reading.outcome, detail=reading.detail)
        self.assertEqual(contract_retry_reason(self.role, result), "verdict_agreement")

    def test_a_denial_is_checked_the_same_way(self) -> None:
        criteria = [{"criterion": "a", "status": "not_verified", "evidence": "e", "ran": ["make x"]}]
        text = f"Looked.\n\n{verdict(criteria, findings=[finding('S2')])}\nDENY: no"
        reading = read_completion(self.role, text, commands=[])
        self.assertIn("cites `make x`", reading.detail)
        self.assertEqual(read_completion(self.role, text, commands=["make x"]).outcome, "deny")

    def test_commands_that_were_run_are_confirmed_and_unknown_commands_are_not_checked(self) -> None:
        criteria = [{"criterion": "a", "status": "verified", "evidence": "e", "ran": ["pytest -q"]}]
        self.assertEqual(self.approve(criteria, commands=["pytest -q"]).outcome, "approve")
        # A caller that does not know the commands skips the lookup of `ran`, but a
        # role whose approvals need tests is not taken on its word (FOR-239).
        unknown = self.approve(criteria, commands=None)
        self.assertEqual(unknown.outcome, "error")
        self.assertIn("the commands the review ran are not known", unknown.detail)
        output = replace(self.role.completion.output, approve_needs_tests=False)
        plain = replace(self.role, completion=replace(self.role.completion, output=output))
        text = f"Looked.\n\n{verdict(criteria)}\nAPPROVE"
        self.assertEqual(read_completion(plain, text, commands=None).outcome, "approve")

    def test_checked_needs_a_command_or_a_file_or_a_judgement(self) -> None:
        ran = {"criterion": "a", "status": "verified", "evidence": "e", "ran": ["t"]}
        read = {"criterion": "b", "status": "verified", "evidence": "e", "read": ["f.py"]}
        judged = {"criterion": "c", "status": "judgement", "evidence": "a reason", "from_report": True}
        self.assertEqual(self.approve([ran, read, judged], "checked", ["t"]).outcome, "approve")
        report = {"criterion": "d", "status": "verified", "evidence": "the report says so", "from_report": True}
        reading = self.approve([ran, report], "checked", ["t"])
        self.assertEqual(reading.outcome, "error")
        self.assertIn("a command it ran or a file it read", reading.detail)
        self.assertIn("d", reading.detail)
        self.assertIn("read the code", reading.detail)

    def test_ran_needs_a_command_or_a_judgement(self) -> None:
        ran = {"criterion": "a", "status": "verified", "evidence": "e", "ran": ["t"]}
        read = {"criterion": "b", "status": "verified", "evidence": "e", "read": ["f.py"]}
        judged = {"criterion": "c", "status": "judgement", "evidence": "a reason"}
        self.assertEqual(self.approve([ran, judged], "ran", ["t"]).outcome, "approve")
        reading = self.approve([ran, read], "ran", ["t"])
        self.assertEqual(reading.outcome, "error")
        self.assertIn("a command it ran, or judgement with its reason", reading.detail)
        self.assertIn("b", reading.detail)
        # What it says to do is what this role accepts: never "read the code".
        self.assertIn("Reading a file is not enough for this role", reading.detail)
        self.assertNotIn("read the code", reading.detail)

    def test_stated_is_the_reviewers_word(self) -> None:
        report = {"criterion": "d", "status": "verified", "evidence": "the report", "from_report": True}
        self.assertEqual(self.approve([report], "stated", commands=[]).outcome, "approve")
        # A cited command is still looked for.
        cited = {"criterion": "d", "status": "verified", "evidence": "e", "ran": ["x"]}
        self.assertEqual(self.approve([cited], "stated", commands=[]).outcome, "error")

    def test_a_role_names_what_an_approval_needs_or_gets_the_default(self) -> None:
        from foreman.definitions.roles import RoleLoadError, load_role_text

        text = (default_roles_dir() / "code_reviewer.toml").read_text(encoding="utf-8")
        for needs in ("checked", "ran", "stated"):
            role = load_role_text(text.replace('approve_needs = "checked"', f'approve_needs = "{needs}"'), "r.toml")
            self.assertEqual(role.completion.output.approve_needs, needs)
        bare = load_role_text(text.replace('approve_needs = "checked"\n', ""), "r.toml")
        self.assertEqual(bare.completion.output.approve_needs, "checked")
        with self.assertRaises(RoleLoadError):
            load_role_text(text.replace('approve_needs = "checked"', 'approve_needs = "trust"'), "r.toml")


class RecordedCommandsTests(unittest.TestCase):
    """The commands Foreman recorded during the review run are what ``ran`` is checked against."""

    def tally(self, session_id=None):
        from foreman.engine.agent_step import _NativeRunTally

        role = load_roles(default_roles_dir())["code_reviewer"]
        return _NativeRunTally(role=role, session_id=session_id, task_criteria=1)

    def finish(self, tally, cited, ran):
        for command in [*ran, TESTS]:
            tally.absorb("agent.command", {"command": command, "cwd": "/w"})
        criteria = [{"criterion": "a", "status": "verified", "evidence": "e", "ran": cited}]
        message = f"Looked.\n\n{verdict(criteria)}\nAPPROVE"
        tally.absorb("agent.message", {"text": message, "phase": "final_answer"})
        tally.absorb("agent.completed", {})
        return tally

    def test_a_command_the_run_made_is_confirmed(self) -> None:
        tally = self.finish(self.tally(), ["./venv/bin/python -m pytest tests/test_x.py"], ["ls", "./venv/bin/python -m pytest tests/test_x.py -q"])
        self.assertEqual(tally.outcome, "approve")

    def test_a_command_the_run_did_not_make_ends_the_step_as_a_disagreement(self) -> None:
        tally = self.finish(self.tally(), ["pytest tests/test_x.py"], ["ls"])
        self.assertEqual(tally.outcome, "error")
        self.assertIn("criterion 1 cites `pytest tests/test_x.py`, which the review did not run", tally.detail)

    def test_a_run_that_resumes_a_session_is_checked_against_the_whole_session(self) -> None:
        from foreman.engine.agent_step import _NativeRunTally

        role = load_roles(default_roles_dir())["code_reviewer"]
        # The retry ran nothing itself; the run before it, in the same session, did.
        earlier = _NativeRunTally(role=role, session_id="s1", task_criteria=1, earlier_commands=["pytest tests/test_x.py"])
        self.assertEqual(self.finish(earlier, ["pytest tests/test_x.py"], []).outcome, "approve")
        # A retry is never taken unchecked: nothing in the session ran it.
        fabricated = self.finish(self.tally(session_id="s1"), ["pytest tests/test_x.py"], [])
        self.assertEqual(fabricated.outcome, "error")
        self.assertIn("which the review did not run", fabricated.detail)

    def test_a_retry_that_did_not_resume_cannot_cite_the_first_sessions_commands(self) -> None:
        from foreman.engine.agent_step import _NativeRunTally

        role = load_roles(default_roles_dir())["code_reviewer"]

        def retry():
            return _NativeRunTally(
                role=role, session_id="s1", task_criteria=1, earlier_commands=["pytest tests/test_x.py", TESTS]
            )

        def answer(tally):
            criteria = [{"criterion": "a", "status": "verified", "evidence": "e", "ran": ["pytest tests/test_x.py"]}]
            tally.absorb("agent.message", {"text": f"Looked.\n\n{verdict(criteria)}\nAPPROVE", "phase": "final_answer"})
            tally.absorb("agent.completed", {})
            return tally

        # It resumed: the session's earlier commands are its own.
        resumed = retry()
        resumed.absorb("agent.session", {"session_id": "s1"})
        self.assertEqual(answer(resumed).outcome, "approve")
        # The backend refused the resume and a fresh session started: they are not.
        dropped = retry()
        dropped.absorb("agent.infra_error", {"next_attempt": "session_dropped", "dropped_session_id": "s1"})
        dropped.absorb("agent.session", {"session_id": "s2"})
        self.assertEqual(answer(dropped).outcome, "error")
        self.assertIn("which the review did not run", dropped.detail)
        # Whatever the reason, a verdict from another session is checked against that session.
        other = retry()
        other.absorb("agent.session", {"session_id": "s2"})
        self.assertEqual(answer(other).outcome, "error")
        # What the fresh session ran itself counts.
        fresh = retry()
        fresh.absorb("agent.infra_error", {"next_attempt": "session_dropped", "dropped_session_id": "s1"})
        fresh.absorb("agent.session", {"session_id": "s2"})
        for command in ("pytest tests/test_x.py", TESTS):
            fresh.absorb("agent.command", {"command": command, "cwd": "/w"})
        self.assertEqual(answer(fresh).outcome, "approve")


class AgreementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.role = load_roles(default_roles_dir())["code_reviewer"]

    def read(self, record: str, decision: str):
        return read_completion(self.role, f"Looked.\n\n{record}\n{decision}", commands=[TESTS])

    def assert_disagrees(self, reading, *words: str) -> None:
        self.assertEqual(reading.outcome, "error")
        self.assertTrue(reading.detail.startswith(VERDICT_PROBLEM_PREFIX), reading.detail)
        for word in words:
            self.assertIn(word, reading.detail)

    def test_an_approval_with_no_serious_finding_and_every_criterion_checked_stands(self) -> None:
        record = verdict(
            criteria=[
                {"criterion": "a", "status": "verified", "evidence": "e", "read": ["f.py"]},
                {"criterion": "b", "status": "judgement", "evidence": "read it"},
            ],
            findings=[finding("S3"), finding("S4")],
        )
        reading = self.read(record, "APPROVE")
        self.assertEqual(reading.outcome, "approve")
        # The S3 and S4 findings are kept with the review.
        self.assertEqual(
            [f["severity"] for f in reading.record["fields"]["findings"]], ["S3", "S4"]
        )
        self.assertEqual(reading.record["kind"], "review_verdict")

    def test_an_approval_with_an_s1_or_s2_finding_is_an_error(self) -> None:
        for severity in ("S1", "S2"):
            with self.subTest(severity):
                reading = self.read(verdict(findings=[finding("S3"), finding(severity)]), "APPROVE")
                self.assert_disagrees(reading, "APPROVE", "blocking finding", severity)
                self.assertIsNotNone(reading.record)

    def test_an_approval_with_a_criterion_not_verified_is_an_error_naming_it(self) -> None:
        record = verdict(criteria=[
            {"criterion": "The page shows it", "status": "not_verified", "evidence": "not opened"},
        ])
        self.assert_disagrees(self.read(record, "APPROVE"), "not verified", "The page shows it")

    def test_a_denial_or_a_steer_with_no_s1_or_s2_finding_is_an_error(self) -> None:
        for decision in ("DENY: no.", "STEER: do this."):
            for findings in ([], [finding("S3"), finding("S4")]):
                with self.subTest(decision=decision, findings=len(findings)):
                    reading = self.read(verdict(findings=findings), decision)
                    self.assert_disagrees(reading, decision.split(":")[0], "no S1 or S2 finding")

    def test_a_denial_or_a_steer_with_a_serious_finding_stands(self) -> None:
        for decision, outcome in (("DENY: broken.", "deny"), ("STEER: fix it.", "steer")):
            for severity in ("S1", "S2"):
                with self.subTest(outcome=outcome, severity=severity):
                    reading = self.read(
                        verdict(
                            criteria=[{"criterion": "a", "status": "not_verified", "evidence": "e"}],
                            findings=[finding(severity)],
                        ),
                        decision,
                    )
                    self.assertEqual(reading.outcome, outcome)
                    # The developer is handed the reason and the findings behind it.
                    self.assertTrue(reading.detail.startswith(decision.split(": ", 1)[1]))
                    self.assertIn(f"- {severity}: Something.", reading.detail)

    def test_an_approval_listing_no_criteria_of_a_task_that_has_some_is_an_error(self) -> None:
        text = f"Looked.\n\n{verdict(criteria=[])}\nAPPROVE"
        reading = read_completion(self.role, text, task_criteria=2, commands=[TESTS])
        self.assert_disagrees(reading, "without listing")
        # A task with no criteria may be approved with none listed.
        self.assertEqual(read_completion(self.role, text, task_criteria=0, commands=[TESTS]).outcome, "approve")

    def test_a_verdict_that_leaves_out_one_of_the_tasks_criteria_is_refused(self) -> None:
        text = f"Looked.\n\n{verdict()}\nAPPROVE"
        reading = read_completion(self.role, text, task_criteria=2, commands=[TESTS])
        self.assert_disagrees(reading, "lists 1 of the task's 2")
        self.assertEqual(read_completion(self.role, text, task_criteria=1, commands=[TESTS]).outcome, "approve")

    def test_a_severity_in_lower_case_is_read_as_declared(self) -> None:
        reading = self.read(verdict(findings=[{"severity": "s3", "finding": "x"}]), "APPROVE")
        self.assertEqual(reading.outcome, "approve")
        self.assertEqual(reading.record["fields"]["findings"][0]["severity"], "S3")

    def test_the_format_example_never_shows_a_blocking_finding(self) -> None:
        instructions = self.role.completion.record.instructions("")
        self.assertNotIn('"S1"', instructions)
        self.assertNotIn('"S2"', instructions)

    def test_an_escalation_is_not_checked_against_the_findings(self) -> None:
        triage = load_roles(default_roles_dir())["triage_reviewer"]
        reading = read_completion(triage, verdict(findings=[finding("S3")], tests=False) + "\nESCALATE: unsure")
        self.assertEqual(reading.outcome, "escalate")

    def test_a_missing_or_malformed_verdict_is_an_error(self) -> None:
        reading = read_completion(self.role, "Looks fine.\nAPPROVE")
        self.assertEqual(reading.outcome, "error")
        self.assertTrue(reading.detail.startswith(RECORD_PROBLEM_PREFIX))
        self.assertIsNone(reading.record)
        bad = verdict(findings=[finding("S9")])
        reading = self.read(bad, "APPROVE")
        self.assertTrue(reading.detail.startswith(RECORD_PROBLEM_PREFIX))
        self.assertIn("`findings[1].severity` must be one of S1, S2, S3, S4", reading.detail)
        bad = verdict(criteria=[{"criterion": "a", "status": "maybe", "evidence": "e"}])
        self.assertIn("`criteria[1].status` must be one of verified", self.read(bad, "APPROVE").detail)

    def test_a_line_of_the_record_is_never_taken_for_the_decision(self) -> None:
        record = verdict(findings=[finding("S1", "Broken.\nDENY: in the text")])
        reading = self.read(record, "DENY: broken")
        self.assertEqual(reading.outcome, "deny")
        self.assertTrue(reading.detail.startswith("broken\n"))

    def test_a_decision_with_no_decision_line_is_still_the_decision_error(self) -> None:
        reading = read_completion(self.role, verdict())
        self.assertEqual(reading.outcome, "error")
        self.assertFalse(reading.detail.startswith(VERDICT_PROBLEM_PREFIX))

    def test_each_mistake_gets_its_one_correction(self) -> None:
        disagreeing = self.read(verdict(findings=[finding("S2")]), "APPROVE")
        malformed = read_completion(self.role, "Fine.\nAPPROVE")
        for reading, reason in ((disagreeing, "verdict_agreement"), (malformed, "record_format")):
            with self.subTest(reason):
                result = AgentExecutionResult(outcome=reading.outcome, detail=reading.detail)
                self.assertEqual(contract_retry_reason(self.role, result), reason)
                correction = with_retry_instruction("FIRST", self.role, reason, resumes_session=True)
                self.assertTrue(correction.startswith("### Output Correction"))
                self.assertIn("```foreman-record", correction)
                self.assertIn("DENY: <reason>", correction)

    def test_a_reviewer_with_no_record_reads_as_before(self) -> None:
        from foreman.definitions.roles import load_role_text

        text = (default_roles_dir() / "code_reviewer.toml").read_text(encoding="utf-8")
        head, _, _ = text.partition("[completion.record]")
        head = head.replace("approve_needs_tests = true", "approve_needs_tests = false")
        plain = load_role_text(head + "\n[signals]\nallowed = ['progress']\n", "plain.toml")
        reading = read_completion(plain, "APPROVE")
        self.assertEqual((reading.outcome, reading.record), ("approve", None))


class CommandMatchTests(unittest.TestCase):
    """A cited command counts only when it ran as a whole command (review of sprint 66)."""

    def test_a_substring_or_a_neighbour_is_not_the_command(self) -> None:
        for cited, ran in (
            ("pytest", "cat pytest.ini"),
            ("ls", "false"),
            ("pytest tests/test_x.py", "echo pytest tests/test_x.py"),
            ("make test", "make test-unit"),
            ("ruff check foreman", "ruff check foreman/engine/verdict.py"),
            ("pytest tests/test_x.py", "pytest tests/test_x.pyc_missing"),
            ("./venv/bin/python -m pytest tests -q", "grep -rn './venv/bin/python -m pytest tests -q' docs/"),
            ("pytest tests", "pytest tests/test_x.py"),
        ):
            with self.subTest(cited=cited, ran=ran):
                self.assertFalse(command_was_run(cited, [ran]))

    def test_the_same_command_however_it_was_wrapped(self) -> None:
        for cited, ran in (
            ("pytest tests/test_x.py", "cd /w && pytest   tests/test_x.py -q"),
            ("pytest tests/test_x.py", "pytest tests/test_x.py 2>&1 | tail -20"),
            ("pytest tests/test_x.py", "pytest tests/test_x.py < /dev/null"),
            ("grep -n 'def check' foreman/engine/verdict.py",
             "/bin/bash -lc 'grep -n '\"'\"'def check'\"'\"' foreman/engine/verdict.py'"),
            ('grep -n "x y" f.py', "grep -n 'x y' f.py"),
            ("ruff check foreman && lint-imports", "ruff check foreman; lint-imports"),
        ):
            with self.subTest(cited=cited, ran=ran):
                self.assertTrue(command_was_run(cited, [ran]))
        self.assertTrue(command_was_run("a && b", ["a", "b"]))
        self.assertFalse(command_was_run("a && b", ["a"]))

    def test_a_wrapper_that_only_sets_how_it_runs_is_not_part_of_the_command(self) -> None:
        """Sprint 70: a reviewer ran its tests under ``timeout 600`` and cited them without it."""

        cited = "npx vitest run src/pages/task/TaskPage.test.jsx"
        for ran in (
            "cd frontend && timeout 600 npx vitest run src/pages/task/TaskPage.test.jsx 2>&1 | tail -8",
            "timeout -k 10 --signal=KILL 5m npx vitest run src/pages/task/TaskPage.test.jsx",
            "env -u FOREMAN_DB CI=1 npx vitest run src/pages/task/TaskPage.test.jsx",
            "CI=1 FOREMAN_DB= npx vitest run src/pages/task/TaskPage.test.jsx",
            "time nice -n 5 nohup npx vitest run src/pages/task/TaskPage.test.jsx",
            "/usr/bin/timeout 60 npx vitest run src/pages/task/TaskPage.test.jsx",
        ):
            with self.subTest(ran=ran):
                self.assertTrue(command_was_run(cited, [ran]))
        self.assertTrue(command_was_run("timeout 600 " + cited, [cited]))

    def test_a_wrapper_does_not_make_another_command_match(self) -> None:
        for cited, ran in (
            ("pytest x", "timeout 600 echo pytest x"),
            ("pytest x", "timeout pytest x"),
            ("pytest x", "env -S 'pytest x'"),
            ("pytest x", "env CI=1 pytest y"),
            ("timeout 5 pytest x", "timeout 5 pytest y"),
        ):
            with self.subTest(cited=cited, ran=ran):
                self.assertFalse(command_was_run(cited, [ran]))

    def test_a_command_inside_a_group_was_run(self) -> None:
        cited = "./venv/bin/python -m pytest tests/test_routes_on_facts.py -q"
        for ran in (
            "(python -m pytest tests/test_routes_on_facts.py -q 2>&1 || ./venv/bin/python -m pytest tests/test_routes_on_facts.py -q 2>&1) | tail -8",
            "(./venv/bin/python -m pytest tests/test_routes_on_facts.py -q)",
            "{ ./venv/bin/python -m pytest tests/test_routes_on_facts.py -q; } | tail -3",
            "cd /w && (./venv/bin/python -m pytest tests/test_routes_on_facts.py -q)",
        ):
            with self.subTest(ran=ran):
                self.assertTrue(command_was_run(cited, [ran]))

    def test_what_did_not_run_in_a_group_is_not_matched(self) -> None:
        for cited, ran in (
            ("pytest x", "echo pytest x"),
            ("pytest x", "echo '(pytest x)'"),
            ("pytest x", "echo \"(pytest x)\""),
            ("pytest x", "(echo pytest x)"),
            ("pytest x", "(pytest y || true)"),
            ("pytest x", "{ echo pytest x; }"),
        ):
            with self.subTest(ran=ran):
                self.assertFalse(command_was_run(cited, [ran]))

    def test_a_command_only_named_in_text_or_defined_is_not_matched(self) -> None:
        """Sprint 69 review: none of these runs the cited command."""

        cited = "./venv/bin/python -m pytest tests -q"
        for ran in (
            "cat > /tmp/notes.md <<'EOF'\n- suite passes (./venv/bin/python -m pytest tests -q)\nEOF",
            "cat <<EOF\n(./venv/bin/python -m pytest tests -q)\nEOF",
            "python3 - <<'EOF'\nprint('(./venv/bin/python -m pytest tests -q)')\nEOF",
            "run() { ./venv/bin/python -m pytest tests -q; }",
            "cmd=(./venv/bin/python -m pytest tests -q); echo ${cmd[@]}",
            "echo verified (./venv/bin/python -m pytest tests -q)",
            "echo { ./venv/bin/python -m pytest tests -q; }",
            "bash -c 'echo (./venv/bin/python -m pytest tests -q)'",
            "echo \\$(./venv/bin/python -m pytest tests -q)",
        ):
            with self.subTest(ran=ran):
                self.assertFalse(command_was_run(cited, [ran]))

    def test_a_command_on_its_own_line_after_a_heredoc_was_run(self) -> None:
        ran = "cat > /tmp/n <<'EOF'\nnotes\nEOF\n./venv/bin/python -m pytest tests -q"
        self.assertTrue(command_was_run("./venv/bin/python -m pytest tests -q", [ran]))

    def test_a_command_substitution_runs_what_is_inside_it(self) -> None:
        self.assertTrue(command_was_run("pytest x", ["echo $(pytest x)"]))
        self.assertFalse(command_was_run("pytest x", ["echo \"$(pytest y)\""]))


class JudgementAndOldRolesTests(unittest.TestCase):
    setUp = BasisTests.setUp
    approve = BasisTests.approve
    def test_a_judgement_says_why(self) -> None:
        # The record itself refuses a blank evidence, whatever the role asks.
        bare = {"criterion": "It works", "status": "judgement", "evidence": "  "}
        for needs in ("checked", "ran", "stated"):
            with self.subTest(needs):
                reading = self.approve([bare], needs)
                self.assertEqual(reading.outcome, "error")
                self.assertIn("evidence", reading.detail)

    def test_a_reviewer_written_before_the_basis_is_taken_on_its_word(self) -> None:
        from foreman.definitions.roles import load_role_text

        text = (default_roles_dir() / "code_reviewer.toml").read_text(encoding="utf-8")
        start = text.index('[[completion.record.fields.fields]]\nname = "ran"')
        end = text.index("[[completion.record.fields]]", start)
        old_text = (text[:start] + text[end:]).replace("approve_needs_tests = true", "approve_needs_tests = false")
        old = load_role_text(old_text, "old.toml")
        record = "```foreman-record\n" + json.dumps({
            "criteria": [{"criterion": "a", "status": "verified", "evidence": "read the code"}],
            "tests": [],
            "findings": [],
        }) + "\n```"
        reading = read_completion(old, f"Looked.\n\n{record}\nAPPROVE", task_criteria=["a"])
        self.assertEqual(reading.outcome, "approve", reading.detail)

    def test_a_role_that_cannot_run_commands_cannot_ask_for_ran(self) -> None:
        from foreman.definitions.roles import RoleLoadError, load_role_text

        text = (default_roles_dir() / "triage_reviewer.toml").read_text(encoding="utf-8")
        with self.assertRaises(RoleLoadError) as caught:
            load_role_text(text.replace('approve_needs = "checked"', 'approve_needs = "ran"'), "t.toml")
        self.assertIn("could never approve", str(caught.exception))

    def test_the_prompt_says_the_roles_own_rule(self) -> None:
        from foreman.definitions.roles import load_role_text

        text = (default_roles_dir() / "code_reviewer.toml").read_text(encoding="utf-8")
        role = load_role_text(text.replace('approve_needs = "checked"', 'approve_needs = "ran"'), "r.toml")
        prompt = role.render_prompt({"developer_report": "r", "acceptance_criteria": "c"})
        self.assertIn(APPROVE_NEEDS_RULES["ran"], prompt)


class TestsRunTests(unittest.TestCase):
    """The code reviewer builds and runs what it reviews (FOR-221)."""

    def setUp(self) -> None:
        self.role = load_roles(default_roles_dir())["code_reviewer"]

    def read(self, tests, decision="APPROVE", commands=None, findings=None):
        text = f"Looked.\n\n{verdict(findings=findings, tests=tests)}\n{decision}"
        return read_completion(self.role, text, commands=commands)

    def test_the_shipped_reviewer_runs_on_the_projects_model_with_time_and_spend_to_test(self) -> None:
        self.assertEqual(self.role.agent.model, "")
        self.assertEqual(self.role.agent.model_ladder, ())
        self.assertEqual(self.role.completion.timeout_minutes, 30)
        self.assertEqual(self.role.completion.max_cost_usd, 15.0)
        self.assertIn("Bash", self.role.agent.tools.allowed)
        self.assertTrue(self.role.completion.output.approve_needs_tests)
        fields = {f.name: f for f in self.role.completion.record.fields}
        self.assertEqual([(f.name, f.required) for f in fields["tests"].fields], [("command", True), ("result", True), ("detail", True)])
        self.assertEqual(fields["tests"].fields[1].choices, ("passed", "failed", "could_not_run"))
        prompt = self.role.render_prompt({"test_command": "make test", "developer_report": "r"})
        self.assertIn("The project's test command is `make test`", prompt)
        self.assertIn("do not run the\nwhole command again", prompt)
        self.assertIn("run the tests that cover the change yourself", prompt)
        self.assertIn("command exactly as written when you cannot tell which they are", prompt)
        self.assertIn("with its result", prompt)
        self.assertIn("refused a\nsecond time, the task stops for a person", prompt)

    def test_an_approval_that_lists_no_tests_is_refused(self) -> None:
        reading = self.read([])
        self.assertEqual(reading.outcome, "error")
        self.assertTrue(reading.detail.startswith(VERDICT_PROBLEM_PREFIX))
        self.assertIn("without running the tests that cover the change", reading.detail)
        result = AgentExecutionResult(outcome=reading.outcome, detail=reading.detail)
        self.assertEqual(contract_retry_reason(self.role, result), "verdict_agreement")

    def test_an_approval_that_lists_the_tests_it_ran_stands(self) -> None:
        tests = [{"command": "make test", "result": "passed", "detail": "4 tests"}]
        self.assertEqual(self.read(tests, commands=["cd /w && make test 2>&1 | tail -5"]).outcome, "approve")

    def test_a_listed_test_command_the_review_did_not_run_is_refused(self) -> None:
        tests = [{"command": "make test", "result": "passed", "detail": "4 tests"}]
        reading = self.read(tests, commands=["make lint"])
        self.assertEqual(reading.outcome, "error")
        self.assertIn("`tests` lists `make test`, which the review did not run", reading.detail)

    def approves(self, command, result="passed", detail="4 tests", ran=None, test_command=""):
        entry = {"command": command, "result": result, "detail": detail}
        text = f"Looked.\n\n{verdict(tests=[entry])}\nAPPROVE"
        commands = [command] if ran is None else ran
        return read_completion(self.role, text, commands=commands, test_command=test_command)

    def test_a_command_that_runs_no_tests_does_not_carry_an_approval(self) -> None:
        for command in ("ls", "git status", "grep -rn pytest docs/", "make lint", "npm run build"):
            with self.subTest(command):
                reading = self.approves(command)
                self.assertEqual(reading.outcome, "error")
                self.assertIn(f"`{command}` is not a command that runs tests", reading.detail)
                result = AgentExecutionResult(outcome=reading.outcome, detail=reading.detail)
                self.assertEqual(contract_retry_reason(self.role, result), "verdict_agreement")
        # Beside a test that ran and passed, it does no harm.
        both = [
            {"command": "ls", "result": "passed", "detail": "x"},
            {"command": "pytest tests/x.py", "result": "passed", "detail": "4"},
        ]
        text = f"Looked.\n\n{verdict(tests=both)}\nAPPROVE"
        self.assertEqual(read_completion(self.role, text, commands=["ls", "pytest tests/x.py"]).outcome, "approve")

    def test_a_run_that_only_collects_does_not_stand_for_the_tests(self) -> None:
        # Flags may differ between what is cited and what ran, but not these.
        self.assertEqual(self.approves("pytest tests/x.py", ran=["pytest -q tests/x.py"]).outcome, "approve")
        for ran in ("pytest --collect-only tests/x.py", "pytest --co tests/x.py", "pytest tests/x.py --help"):
            with self.subTest(ran):
                self.assertEqual(self.approves("pytest tests/x.py", ran=[ran]).outcome, "error")
        self.assertEqual(self.approves("pytest --collect-only tests/x.py").outcome, "error")

    def test_the_result_is_read(self) -> None:
        failed = self.approves("pytest tests/x.py", result="failed", detail="2 of 4")
        self.assertEqual(failed.outcome, "error")
        self.assertIn("no test run that passed", failed.detail)
        self.assertIn("`pytest tests/x.py` failed", failed.detail)
        # Tests the sandbox cannot run still carry an approval, with the reason (ADR-0052).
        stopped = self.approves("pytest tests/x.py", result="could_not_run", detail="the database is not reachable")
        self.assertEqual(stopped.outcome, "approve")
        ran = ["pytest tests/x.py", "pytest tests/y.py"]
        unexplained = [{"command": "pytest tests/x.py", "result": "could_not_run", "detail": " "}]
        problem = check_verdict("approve", {"tests": unexplained}, commands=ran, needs_tests=True)
        self.assertIn("could not run and its `detail` does not say what stopped it", problem)
        loose = [{"command": "pytest tests/x.py", "result": "mostly fine"}]
        problem = check_verdict("approve", {"tests": loose}, commands=ran, needs_tests=True)
        self.assertIn("none of passed, failed, could_not_run", problem)
        # The record itself takes only the three values.
        self.assertEqual(self.approves("pytest tests/x.py", result="not run").outcome, "error")
        # One that passed beside one that failed is the reviewer's call (a failure it did not cause).
        mixed = [
            {"command": "pytest tests/x.py", "result": "failed", "detail": "1"},
            {"command": "pytest tests/y.py", "result": "passed", "detail": "4"},
        ]
        self.assertIsNone(check_verdict("approve", {"tests": mixed}, commands=ran, needs_tests=True))

    def test_the_projects_test_command_and_its_own_script_run_tests(self) -> None:
        configured = "scripts/check.sh --fast && ./venv/bin/python tools/run_suite.py unit"
        for command in (
            "scripts/check.sh",
            "./scripts/check.sh tests/x",
            "bash scripts/check.sh",
            "./venv/bin/python tools/run_suite.py unit tests/test_x.py",
            "python tools/run_suite.py integration",
        ):
            with self.subTest(command):
                self.assertEqual(self.approves(command, test_command=configured).outcome, "approve")
                self.assertEqual(self.approves(command).outcome, "error")
        for command in ("scripts/check.sh --help", "scripts/other.sh", "python tools/other.py unit"):
            with self.subTest(command):
                self.assertEqual(self.approves(command, test_command=configured).outcome, "error")
        # A narrowing adds words to the configured command; another target is another command.
        self.assertEqual(self.approves("just verify api", test_command="just verify").outcome, "approve")
        self.assertEqual(self.approves("just build", test_command="just verify").outcome, "error")

    #: The finding's project (FOR-F342).
    MODULE = './venv/bin/python -m tests.run --report "$DIR"'

    def test_a_run_of_the_projects_module_without_its_report_option_is_a_narrowed_run(self) -> None:
        cited = "./venv/bin/python -m tests.run --jobs 1 tests.test_queue"
        entry = {"command": cited, "result": "passed", "detail": "140 tests"}
        text = f"Looked.\n\n{verdict(tests=[entry])}\nAPPROVE"
        for exit_code, outcome in ((0, "approve"), (1, "error")):
            with self.subTest(exit_code):
                ran = RanCommand(f"cd /w && {cited}", exit_code, exit_code != 0)
                reading = read_completion(self.role, text, commands=[ran], test_command=self.MODULE)
                self.assertEqual(reading.outcome, outcome, reading.detail)
                self.assertEqual(exit_of_test(cited, [ran], self.MODULE), (ran, ""))
                # Recorded as any test run is: the command, and the exit the runner gave.
                (fact,) = confirmed_commands({"tests": [entry]}, [ran], test_command=self.MODULE)
                self.assertEqual((fact["command"], fact["exit_code"]), (cited, exit_code))
        self.assertIn("exited with status 1", reading.detail)

    def test_the_projects_own_program_counts_with_any_options_or_chosen_tests(self) -> None:
        report = '--report "$FOREMAN_TEST_REPORT_DIR"'
        for configured, command in (
            (self.MODULE, "./venv/bin/python -m tests.run"),
            (self.MODULE, "python3.12 -X dev -m tests.run -v tests.test_queue tests.test_store"),
            (self.MODULE, "timeout 600 ./venv/bin/python -m tests.run --report /tmp/r --jobs=2"),
            (f"uv run --group test python -m tests.run {report}", "uv run python -m tests.run tests.test_queue"),
            (f"scripts/test.sh {report} unit", "bash scripts/test.sh --jobs 1"),
            (f"just verify {report}", "just verify api"),
            (f"just verify {report} api", "just verify --report /tmp/r api"),
            ("python -m coverage run -m tests.run --output x.xml", "python -m coverage run -m tests.run tests.test_queue"),
        ):
            with self.subTest(command):
                reading = self.approves(command, test_command=configured)
                self.assertEqual(reading.outcome, "approve", reading.detail)

    def test_nodes_own_test_runner_needs_only_its_test_option(self) -> None:
        destination = '"$FOREMAN_TEST_REPORT_DIR/node.xml"'
        for options in (
            "",
            f" --test-reporter=junit --test-reporter-destination={destination}",
            f" --test-reporter junit --test-reporter-destination {destination}",
            " --test-concurrency=4",
            " --test-concurrency 4",
            " --experimental-test-coverage",
            " --import tsx test/",
        ):
            configured = f"node --test{options}"
            for command in (
                "node --test",
                "node --test test/queue.test.js",
                "node --test --test-concurrency=1 test/queue.test.js",
                "node --test-reporter spec --import ./setup.mjs --test test/queue.test.js",
                configured,
            ):
                with self.subTest(configured=configured, command=command):
                    reading = self.approves(command, test_command=configured)
                    self.assertEqual(reading.outcome, "approve", reading.detail)
            for command in (
                "node server.js",
                "node server.js --test",
                "node --import tsx server.js",
                "node --test-reporter=junit server.js",
                "node -e 'run()' --test",
            ):
                with self.subTest(configured=configured, command=command):
                    reading = self.approves(command, test_command=configured)
                    self.assertEqual(reading.outcome, "error")
                    self.assertIn("the option --test is missing", reading.detail)
            for command in ("echo node --test", "node --test --help"):
                with self.subTest(configured=configured, command=command):
                    self.assertEqual(self.approves(command, test_command=configured).outcome, "error")

    def test_a_command_that_is_not_the_projects_test_program_is_refused_with_what_differs(self) -> None:
        other = "not `python -m tests.run`"
        for configured, command, differs in (
            (self.MODULE, "grep -rn 'python -m tests.run' docs", f"it starts `grep`, {other}"),
            (self.MODULE, "echo ./venv/bin/python -m tests.run", f"it starts `echo`, {other}"),
            (self.MODULE, "cat tests/run.py", f"it starts `cat`, {other}"),
            (self.MODULE, "./venv/bin/python -m tests.runner", f"it starts `python -m tests.runner`, {other}"),
            (self.MODULE, "./venv/bin/python -m py_compile tests/run.py", f"it starts `python -m py_compile`, {other}"),
            (self.MODULE, "./venv/bin/python -m pip show tests.run", f"it starts `python -m pip`, {other}"),
            (self.MODULE, "./venv/bin/python tools/x.py -m tests.run", f"it starts `tools/x.py`, {other}"),
            (self.MODULE, "./venv/bin/python -c 'import tests.run' -m tests.run", other),
            (self.MODULE, "./venv/bin/python -m tests.run --list", "with the option --list no test runs"),
            ("just verify --suite unit", "just verify api", "the option --suite is missing"),
            ("just verify --suite unit", "just verify --suite slow", "the option --suite has another value than `unit`"),
            ("just verify api", "just api", "`verify` is missing"),
            ("just verify api", "just api verify", "`just verify api` must come first"),
            ("just verify", "make lint", "it starts `make`, not `just`"),
            ('node --test --output "$DIR"', "node server.js", "the option --test is missing"),
            ("python -m coverage run -m tests.run", "python -m coverage report", "`run` is missing"),
            ("python -m coverage run -m tests.run", "python -m django migrate", "the option -m has another value than `coverage`"),
        ):
            with self.subTest(command):
                reading = self.approves(command, test_command=configured)
                self.assertEqual(reading.outcome, "error")
                self.assertIn(f"`{command}` is not a command that runs tests", reading.detail)
                self.assertIn(differs, reading.detail)

    def test_a_run_in_a_form_that_runs_nothing_names_the_option(self) -> None:
        cited = "./venv/bin/python -m tests.run tests.test_queue"
        reading = self.approves(cited, ran=[f"{cited} --dry-run"], test_command=self.MODULE)
        self.assertEqual(reading.outcome, "error")
        self.assertIn("only in a form that runs no tests: with the option --dry-run no test runs", reading.detail)

    def test_what_a_test_run_is(self) -> None:
        def runs(command, configured=""):
            parts = command_parts(command)
            return any(runs_tests(part, command_parts(configured)) for part in parts)

        for command in (
            "pytest", "py.test -x tests", "./venv/bin/python -m pytest tests -n auto -q", "python3.12 -m unittest tests.test_x",
            "uv run pytest tests/x.py", "poetry run python -m pytest", "npm test", "npm --prefix frontend test -- x",
            "npm run test:unit", "pnpm test", "yarn test", "yarn vitest run src/x.test.js", "npx vitest run x",
            "pnpm exec jest x", "vitest", "jest --ci", "dotnet test", "cargo test -p x", "cargo nextest run",
            "go test ./...", "mvn -q test", "./mvnw verify", "gradle test", "./gradlew :app:test", "ctest --output-on-failure",
            "make test", "make check", "make test-unit", "tox -e py312", "nox -s tests", "timeout 600 pytest tests",
            "cd frontend && npm test | tail -5",
        ):
            with self.subTest(command):
                self.assertTrue(runs(command))
        for command in (
            "ls", "echo pytest", "python -c 'print(1)'", "python -m pip list", "npm install", "npm run build", "npx eslint .",
            "dotnet build", "cargo build", "go vet ./...", "mvn package -DskipTests", "gradle assemble", "gradle build -x test",
            "make", "make lint", "pytest --collect-only", "pytest --co -q", "pytest --fixtures", "pytest -V", "pytest --version",
            "python -m pytest -h", "npm test -- --help", "jest --listTests", "vitest list", "dotnet test --list-tests",
            "cargo test --no-run", "cargo test -- --list", "go test -list . ./...", "ctest -N", "make -n test", "make test --dry-run",
            "tox -l", "tox list", "nox --list", "mvn test -Dmaven.test.skip=true", "gradle test --dry-run",
        ):
            with self.subTest(command):
                self.assertFalse(runs(command))
        self.assertTrue(ran_as_test("pytest tests/x.py", ["cd /w && pytest tests/x.py -q 2>&1 | tail -3"]))
        self.assertFalse(ran_as_test("pytest tests/x.py", ["pytest tests/y.py"]))

    def test_a_denial_need_not_list_tests_but_what_it_lists_must_have_run(self) -> None:
        serious = [finding("S2")]
        self.assertEqual(self.read([], "DENY: broken", commands=[], findings=serious).outcome, "deny")
        listed = [{"command": "make test", "result": "failed", "detail": "2 of 4"}]
        self.assertEqual(self.read(listed, "DENY: broken", commands=["make test"], findings=serious).outcome, "deny")
        self.assertEqual(self.read(listed, "DENY: broken", commands=[], findings=serious).outcome, "error")

    def test_a_role_without_the_rule_approves_without_tests(self) -> None:
        output = replace(self.role.completion.output, approve_needs_tests=False)
        role = replace(
            self.role, completion=replace(self.role.completion, output=output)
        )
        text = f"Looked.\n\n{verdict(tests=[])}\nAPPROVE"
        self.assertEqual(read_completion(role, text).outcome, "approve")

    def test_the_rule_needs_a_tests_field_and_a_tool_that_runs_commands(self) -> None:
        from foreman.definitions.roles import RoleLoadError, load_role_text

        text = (default_roles_dir() / "code_reviewer.toml").read_text(encoding="utf-8")
        start = text.index('[[completion.record.fields]]\nname = "tests"')
        end = text.index('[[completion.record.fields]]\nname = "findings"')
        with self.assertRaises(RoleLoadError) as caught:
            load_role_text(text[:start] + text[end:], "r.toml")
        self.assertIn("`tests` field", str(caught.exception))
        no_shell = text.replace('allowed = ["Read", "Grep", "Glob", "Bash"]', 'allowed = ["Read", "Grep", "Glob"]')
        with self.assertRaises(RoleLoadError) as caught:
            load_role_text(no_shell, "r.toml")
        self.assertIn("approve_needs_tests", str(caught.exception))
        # The result is one of three values and has its detail, so the guard can read it.
        free_text = text.replace('type = "choice"\nchoices = ["passed", "failed", "could_not_run"]', 'type = "text"')
        self.assertNotEqual(free_text, text)
        with self.assertRaises(RoleLoadError) as caught:
            load_role_text(free_text, "r.toml")
        self.assertIn("passed, failed and could_not_run", str(caught.exception))
        # Without the rule, neither is needed: a project's own reviewer keeps working.
        load_role_text(no_shell.replace("approve_needs_tests = true", "approve_needs_tests = false"), "r.toml")


class RefusedReviewRetryTests(unittest.TestCase):
    """A review a guard refused is done again once, told why (FOR-221)."""

    def setUp(self) -> None:
        self.role = load_roles(default_roles_dir())["code_reviewer"]

    def test_the_retry_carries_the_guards_reason_and_allows_the_work(self) -> None:
        reason = f"{VERDICT_PROBLEM_PREFIX}: criterion 1 cites `make test`, which the review did not run."
        for resumes in (True, False):
            with self.subTest(resumes=resumes):
                prompt = with_retry_instruction(
                    "FIRST", self.role, "verdict_agreement", resumes_session=resumes, refusal=reason
                )
                self.assertEqual(prompt.startswith("FIRST"), not resumes)
                self.assertIn("Foreman refused your review", prompt)
                self.assertIn(reason, prompt)
                self.assertIn("Do the review again", prompt)
                self.assertIn("run a command you cite and did not run", prompt)
                self.assertIn("A second refusal stops the task for a person", prompt)
                self.assertNotIn("Do not do more review work", prompt)
                self.assertIn("```foreman-record", prompt)

    def test_an_unread_approval_is_told_to_read_and_run_the_tests(self) -> None:
        prompt = with_retry_instruction("FIRST", self.role, "approved_unread", resumes_session=True)
        self.assertIn("Foreman refused your review", prompt)
        self.assertIn("read the changed files", prompt)
        self.assertIn("run the tests that cover the change", prompt)

    def test_a_format_mistake_still_asks_for_no_more_work(self) -> None:
        prompt = with_retry_instruction("FIRST", self.role, "record_format", resumes_session=True)
        self.assertIn("Do not do more work", prompt)


class CriteriaTextTests(unittest.TestCase):
    def test_a_bullet_that_wraps_is_one_criterion(self) -> None:
        text = "- The first one,\n  which wraps.\n- The second.\n"
        self.assertEqual(criteria_items(text), ["The first one, which wraps.", "The second."])
        self.assertEqual(criteria_items("one\ntwo"), ["one", "two"])

    def test_each_criterion_must_be_listed_once(self) -> None:
        items = ["The loader rejects a bad declaration", "The page shows the report"]
        fields = {"criteria": [{"criterion": items[0]}, {"criterion": items[0]}]}
        self.assertEqual(missing_criteria(fields, items), [items[1]])
        fields = {"criteria": [{"criterion": "the loader rejects a bad declaration."}, {"criterion": "The page shows the report"}]}
        self.assertEqual(missing_criteria(fields, items), [])


if __name__ == "__main__":
    unittest.main()
