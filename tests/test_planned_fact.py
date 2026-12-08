"""The ``planned`` fact: a plan was applied to the task (ADR-0041 section 3, FOR-124).

``label:unclear`` is no longer a special case of fact evaluation: the shipped
workflow writes ``when = ["label:unclear", "not:planned"]``. Every place that
chooses a route (the engine, a gate decision, a proposal's card) reads the same
events, so they give the same answer.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import test_routes_on_facts as routes  # noqa: E402
from foreman.domain.transitions import move_task
from foreman.definitions.routes import fact_words, parse_fact  # noqa: E402
from foreman.definitions.workflows import load_workflow_text, load_workflows  # noqa: E402
from foreman.domain.models import Event, Run  # noqa: E402
from foreman.history.plans import PLAN_EVENT  # noqa: E402
from foreman.history.routes import TaskFacts, resolve_route  # noqa: E402
from foreman.manager.proposals import _gate_of  # noqa: E402
from foreman.mutations.gates import find_gate_stop  # noqa: E402

WORKFLOW = routes.GATE_HEAD + routes.GATE_ROUTES.replace('when = ["label:ui"]', 'when = ["planned"]')


class PlannedFactTests(routes._Repo):
    def _setup(self):
        store, repo = self._store()
        project, _, task = self.seed_project(store, repo_path=repo)
        self._name_groups(store, project)
        project.settings = {**project.settings, "labels": {**project.settings["labels"], "unclear": "x"}}
        store.save_project(project)
        task.status = "blocked"
        move_task(task, "gate", made_by="step", outcome="test", again=True)
        task.labels = ["unclear"]
        store.save_task(task)
        self.workflow = load_workflow_text(
            WORKFLOW, "g.toml", role_outcomes=routes.OUTCOMES, branch_roles=routes.BRANCH_ROLES
        )
        return store, store.get_project(project.id), store.get_task(task.id)

    @staticmethod
    def _applied(store, task, *, refused: bool = False, number: int = 1):
        store.save_run(Run(
            id=f"run-{number}", task_id=task.id, project_id=task.project_id, role_id="planner",
            agent_backend="x", model="m", status="completed", workflow_step="plan",
        ))
        store.save_event(Event(
            id=f"e-{number}", run_id=f"run-{number}", task_id=task.id, project_id=task.project_id,
            event_type="engine.plan_refused" if refused else PLAN_EVENT, payload={"plan_run_id": f"run-{number}"},
        ))

    def test_the_fact_is_parsed_and_said(self):
        self.assertEqual(fact_words(parse_fact("planned")), "a plan applied")
        self.assertEqual(fact_words(parse_fact("not:planned")), "no plan applied")

    def test_a_label_is_only_the_label(self):
        store, project, task = self._setup()
        self._applied(store, task)
        # No hidden exception: the label holds whether or not a plan was applied.
        self.assertTrue(TaskFacts(project, task, store=store).holds(parse_fact("label:unclear")))

    def test_planned_holds_once_a_plan_was_applied_and_a_refused_plan_is_not_one(self):
        store, project, task = self._setup()
        facts = lambda: TaskFacts(project, task, store=store)  # noqa: E731
        self.assertFalse(facts().holds(parse_fact("planned")))
        self.assertTrue(facts().holds(parse_fact("not:planned")))
        self._applied(store, task, refused=True)
        self.assertFalse(facts().holds(parse_fact("planned")))
        self._applied(store, task, number=2)
        self.assertTrue(facts().holds(parse_fact("planned")))
        self.assertFalse(facts().holds(parse_fact("not:planned")))

    def test_the_engine_a_gate_decision_and_a_proposal_give_the_same_answer(self):
        store, project, task = self._setup()

        def answers():
            engine, _ = resolve_route(self.workflow, project, task, "gate", "completion:approve", store=store)
            stop = find_gate_stop(store, task.id, "approve", lambda _p, _t: self.workflow)
            import foreman.definitions.layers as layers

            original = layers.project_definitions
            layers.project_definitions = lambda *_a, **_k: type(
                "D", (), {"workflows": {project.workflow_id: self.workflow}, "roles": {}}
            )()
            try:
                card = _gate_of(store, project, task)
            finally:
                layers.project_definitions = original
            return engine.to_step, stop.next_step.id, card["approve_to"]

        self.assertEqual(answers(), ("merge", "merge", "merge"))
        self._applied(store, task)
        self.assertEqual(answers(), ("extra", "extra", "extra"))

    def test_the_shipped_workflow_routes_unclear_on_planned(self):
        shipped = load_workflows(Path("foreman/data/workflows"))["development_planned"]
        routes_from = shipped.routes_from("route", "completion:go")
        self.assertEqual([r.when for r in routes_from], [("no_criteria",), ("label:unclear", "not:planned"), ()])


if __name__ == "__main__":
    unittest.main()
