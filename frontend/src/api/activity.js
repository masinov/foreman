import { queryString, segment } from "./client";

/** What an item of a project's activity is (`kind`), where it is not a run of a step. */
export const ACTIVITY_KINDS = {
  sprintStarted: "sprint_started",
  sprintFinished: "sprint_finished",
  planProposed: "plan_proposed",
  planConfirmed: "plan_confirmed",
  engineStarted: "engine_started",
  engineStopped: "engine_stopped",
  engineLost: "engine_lost",
  enginePaused: "engine_paused",
  engineResumed: "engine_resumed",
  workPaused: "work_paused",
  workStopped: "work_stopped",
  workResumed: "work_resumed",
  workBlocked: "work_blocked",
  workUnblocked: "work_unblocked",
  taskFiled: "task_filed",
  taskAccepted: "human.task_accepted",
  taskDeclined: "human.task_declined",
  taskBlocked: "human.task_blocked",
  taskUnblocked: "human.task_unblocked",
  taskReopened: "human.task_reopened",
  taskCancelled: "human.task_cancelled",
  taskCompleted: "human.task_completed",
  mergeCorrected: "human.merge_corrected",
  frozenAccepted: "human.frozen_accepted",
  gateReleased: "human.gate_released",
  findingReported: "finding.reported",
  findingAccepted: "finding.accepted",
  findingDeclined: "finding.declined",
  findingDuplicate: "finding.marked_duplicate",
  findingUndone: "finding.decision_undone",
  mandateGiven: "mandate.given",
  mandateChanged: "mandate.changed",
  mandateEnded: "mandate.ended",
  // CI on the default branch, about a commit (`commit_sha`) and the task merged with it.
  ciFailed: "ci.failed",
  ciPassedAgain: "ci.passed_again",
  ciPutAside: "ci.put_aside",
  // What the manager decided while it was in charge: one for each operation of a proposal.
  decidedOrder: "decided.edit_task",
  decidedBlock: "decided.block_task",
  decidedUnblock: "decided.unblock_task",
  decidedSendBack: "decided.send_back",
  decidedAnswer: "decided.answer_question",
  decidedPlan: "decided.plan_tasks",
  decidedFile: "decided.file_task",
};

/** The parts the activity is filtered by; a filter with none asks for everything. */
export const ACTIVITY_FILTERS = [
  { key: "all", label: "Everything", parts: [] },
  { key: "tasks", label: "Tasks", parts: ["tasks", "steps"] },
  { key: "findings", label: "Findings", parts: ["findings"] },
  { key: "sprints", label: "Sprints", parts: ["sprints"] },
  { key: "holds", label: "Pauses and blocks", parts: ["holds"] },
  { key: "worker", label: "Worker", parts: ["worker"] },
];

/** What the workspace lists of every project: all but the steps that only move a task on. */
export const RECENT_PARTS = ["tasks", "findings", "sprints", "holds", "worker"];

/**
 * One page of what happened in a project, or in every project, newest first:
 * `{ items, total }`. `by` is one of listActors, and `q` a part of a key or a
 * title. Without `count` nothing is counted, and the total is null.
 */
export function listActivity(client, { projectId = null, parts = [], by = null, q = "", limit, offset, count, ...options } = {}) {
  const base = projectId ? `/projects/${segment(projectId)}/activity` : "/activity";
  return client
    .get(`${base}${queryString({ part: parts, by: by || undefined, q: q || undefined, limit, offset, count })}`, options)
    .then((payload) => ({ items: payload?.items ?? [], total: payload?.total ?? null }));
}

/** Everyone who did something in a project, whom its activity can be asked for. */
export function listActors(client, projectId, options) {
  return client.get(`/projects/${segment(projectId)}/activity/who`, options).then((payload) => payload?.who ?? []);
}
