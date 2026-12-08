import { segment } from "./client";

// The program that runs a project's work: its worker (ADR-0043). Whether the
// work may go on is a user's holds on it (holds.js), not the worker's state.

/** Start a worker for a project none runs. It works on whatever is started and not held. */
export function startWorker(client, projectId, options) {
  return client.post(`/projects/${segment(projectId)}/agent/start`, {}, options);
}

/**
 * Put a task first in line. Queued for the worker, so it holds whether or not
 * one is up; one is started if none is running. Refused for a held task.
 */
export function runTaskNext(client, projectId, taskId, options) {
  return client.post(`/projects/${segment(projectId)}/agent/start`, { task_id: taskId }, options);
}

/**
 * Lift the worker's wait for a spent usage window: try `backend`'s steps now
 * (every backend's when it is null), as `foreman engine retry` does. Refused
 * when no worker runs the project.
 */
export function retryBackend(client, projectId, backend, options) {
  const body = backend ? { command: "retry", backend } : { command: "retry" };
  return client.post(`/projects/${segment(projectId)}/engine/commands`, body, options);
}
