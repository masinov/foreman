// Workflows and a sprint's visits as the API describes them, for the drawings
// of navigation-draft/10 and 11.
import { fact, move, visit, visitRun } from "./timelineFixture";

const step = (id, role, fields = {}) => ({ id, role, policy: null, max_visits: null, max_tasks: null, needs: [], requires: null, ...fields });
const route = (from, outcome, to, fields = {}) => ({ from, trigger: `completion:${outcome}`, outcome, to, carry_output: false, when: [], ...fields });

/** The drawing's workflow (10): the security review runs only when the changed paths ask for it. */
export const CONDITIONAL = {
  id: "development",
  name: "Standard Development",
  digest: "60d7715aaaa",
  steps: [
    step("develop", "developer", { max_visits: 4 }),
    step("test", "_builtin:run_tests", { needs: ["staging environment"] }),
    step("security_review", "security_reviewer"),
    step("review", "code_reviewer"),
    step("merge_approval", "_builtin:human_gate", { policy: "merge_approval" }),
    step("merge", "_builtin:merge", {
      requires: [
        { name: "tests_passed", level: "engine_ran" },
        { name: "code_review", level: "agent_said" },
      ],
    }),
    step("done", "_builtin:mark_done"),
  ],
  transitions: [
    route("develop", "done", "test"),
    route("test", "success", "security_review", { when: ["changed:security"] }),
    route("test", "success", "review"),
    route("test", "failure", "develop", { carry_output: true }),
    route("security_review", "approve", "review"),
    route("security_review", "deny", "develop"),
    route("review", "approve", "merge_approval"),
    route("review", "deny", "develop"),
    route("merge_approval", "approve", "merge"),
    route("merge_approval", "deny", "develop"),
    route("merge", "success", "done"),
    route("merge", "conflict", "develop"),
  ],
  roles: [],
  requirements: [],
  requirements_enforced: true,
  tasks_on_other_versions: 0,
};

export const SPRINT_CHECKED = {
  id: "sprint_checked",
  name: "A sprint whose branch is checked",
  digest: "beef1230000",
  steps: [
    step("tasks", "_builtin:run_tasks"),
    step("check", "_builtin:run_tests", { max_visits: 3 }),
    step("fix", "_builtin:create_tasks", { max_tasks: 2, from_failure: "check" }),
    step("finish", "_builtin:human_gate", { policy: "sprint_completion" }),
    step("stuck", "_builtin:human_gate"),
    step("close", "_builtin:close_sprint"),
  ],
  transitions: [
    route("tasks", "done", "check"),
    route("check", "success", "finish"),
    route("check", "failure", "fix"),
    route("check", "capped", "stuck"),
    route("fix", "created", "tasks"),
    route("fix", "capped", "stuck"),
    route("finish", "approve", "close"),
    route("finish", "deny", "tasks"),
    route("stuck", "approve", "close"),
    route("stuck", "deny", "tasks"),
  ],
  roles: [],
  requirements: [],
};

const HEAD = "e81d4c0000000000000000000000000000000000";

/** A sprint back at its tasks: its check failed once and created FOR-17 (11). */
export function sprintWorkflowPayload(fields = {}) {
  const failure = fact(
    "tests.result",
    "engine_ran",
    { command: "pytest -q", exit_code: 1, timed_out: false, counts: { tests: 1438, failed: 1, skipped: 0 }, output_tail: "FAILED test_heartbeat_expiry" },
    { commit: HEAD, step: "check", visit: 1 },
  );
  return {
    sprint: { id: "sprint-56", title: "Sprint 56: engine truthfulness", status: "active" },
    instance: { id: "wfi-s", workflow_id: "sprint_checked", digest: SPRINT_CHECKED.digest, chosen_by: "project", started_at: "2026-11-11T09:00:00Z", ended_at: null },
    step: "tasks",
    visits: { tasks: 2, check: 1, fix: 1 },
    workflow: SPRINT_CHECKED,
    entries: [
      { kind: "move", ...move(null, "tasks", "start") },
      visit("tasks", 1, { move_out: move("tasks", "check", "done", { reason: "every task of the sprint is done or cancelled" }) }),
      visit("check", 1, { runs: [visitRun("run-c", "_builtin:run_tests")], engine: [failure], move_out: move("check", "fix", "failure") }),
      visit("fix", 1, {
        engine: [
          fact("tasks.created", "engine_ran", {
            tasks: [{ id: "t-q1", key: "FOR-17", title: "Fix: the tests failed" }],
            made_from: "a failure",
            cap: 2,
            created_before: 0,
            failed_step: "check",
            failure_fact: failure.id,
            merges: [{ task_key: "FOR-10", sha: "aaaaaaa1111" }, { task_key: "FOR-9", sha: null }],
          }),
        ],
        move_out: move("fix", "tasks", "created"),
      }),
      visit("tasks", 2, { open: true, ended_at: null }),
    ],
    ...fields,
  };
}
