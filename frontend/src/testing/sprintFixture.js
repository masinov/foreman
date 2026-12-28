// API answers for the sprint page, on top of the workspace's.
import { counts, on, workspaceRoutes } from "./workspaceFixture";

export const SPRINT_URL = "GET /api/v1/sprints/sprint-56";
export const TASKS_URL = "GET /api/v1/sprints/sprint-56/tasks";
export const WORKFLOW_URL = "GET /api/v1/projects/foreman/workflow";
export const STEPS_URL = "GET /api/v1/sprints/sprint-56/activity?limit=25&offset=0";
export const PROBLEM_STEPS_URL = "GET /api/v1/sprints/sprint-56/activity?only=problems&limit=25&offset=0";
export const NEEDS_YOU_URL = "GET /api/v1/sprints/sprint-56/needs-you?limit=5&offset=0";
export const FINDINGS_URL = "GET /api/v1/sprints/sprint-56/findings";
export const ACCEPTED_URL = "GET /api/v1/projects/foreman/backlog?limit=100&offset=0";

export function sprintPayload(fields = {}) {
  return {
    id: "sprint-56",
    project_id: "foreman",
    title: "Sprint 56: engine truthfulness",
    goal: "What the engine records is what happened.",
    status: "active",
    started_at: on("11-11"),
    completed_at: null,
    picks_own_tasks: false,
    task_counts: { ...counts({ blocked: 1, in_progress: 1, todo: 2, done: 1 }), total: 5 },
    totals: { total_cost_usd: 1.314, total_token_count: 28500, run_count: 12 },
    ...fields,
  };
}

export function taskPayload(id, key, status, fields = {}) {
  return {
    id,
    project_id: "foreman",
    sprint_id: "sprint-56",
    task_key: key,
    title: `Title of ${key}`,
    status,
    workflow_current_step: null,
    awaiting_human_gate: false,
    gate_policy: null,
    checks: null,
    totals: { run_count: 0, total_cost_usd: 0 },
    ...fields,
  };
}

/** Deliberately out of order: the page must sort them. */
export const TASKS = [
  taskPayload("t-done", "FOR-10", "done", {
    workflow_current_step: "done",
    checks: { tests: "passed", review: "approve", commit: "aaaaaaa1111" },
    totals: { run_count: 4, total_cost_usd: 0.4 },
  }),
  taskPayload("t-q1", "FOR-17", "todo"),
  taskPayload("t-run", "FOR-13", "in_progress", { workflow_current_step: "test" }),
  taskPayload("t-merge", "FOR-14", "blocked", {
    workflow_current_step: "merge_approval",
    awaiting_human_gate: true,
    gate_policy: "merge_approval",
    checks: { tests: "passed", review: "approve", commit: "b232eb1aa0c0ffee" },
    totals: { run_count: 12, total_cost_usd: 0.72 },
  }),
  taskPayload("t-q2", "FOR-18", "todo"),
];

export const WORKFLOW = {
  id: "development",
  name: "Development",
  steps: [
    { id: "develop", role: "developer", policy: null },
    { id: "test", role: "_builtin:run_tests", policy: null },
    { id: "review", role: "code_reviewer", policy: null },
    { id: "merge_approval", role: "_builtin:human_gate", policy: "merge_approval" },
    { id: "merge", role: "_builtin:merge", policy: null },
    { id: "done", role: "_builtin:mark_done", policy: null },
  ],
};

/** A row of the sprint's activity, as `GET /sprints/{id}/activity` lists it: a run unless `source` says otherwise. */
export function sprintRun(id, taskId, step, fields = {}) {
  const task = TASKS.find((entry) => entry.id === taskId);
  const role = fields.role_id ?? "developer";
  return {
    source: "run",
    who: fields.source === "event" ? "user" : role.startsWith("_builtin:") ? "foreman" : role,
    id,
    task_id: taskId,
    task_key: task?.task_key ?? null,
    task_title: task?.title ?? taskId,
    at: on("11-11"),
    step,
    role_id: "developer",
    backend: "claude_code",
    model: "sonnet-5-5",
    status: "completed",
    outcome: "done",
    outcome_detail: null,
    commit_sha: null,
    duration_ms: 7000,
    cost_usd: 0.12,
    actor: null,
    ...fields,
  };
}

export function sprintRoutes({ sprint = sprintPayload(), tasks = TASKS, workflow = WORKFLOW, runs = [] } = {}) {
  return {
    ...workspaceRoutes(),
    [SPRINT_URL]: sprint,
    [TASKS_URL]: { tasks },
    [WORKFLOW_URL]: workflow,
    [STEPS_URL]: { items: runs, total: runs.length, limit: 25, offset: 0 },
    [NEEDS_YOU_URL]: { items: [], total: 0 },
    [FINDINGS_URL]: { findings: [] },
    [ACCEPTED_URL]: { tasks: [], total: 0, counts: {}, triage: "human" },
  };
}

