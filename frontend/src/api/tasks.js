import { queryString, segment } from "./client";

const task = (taskId) => `/tasks/${segment(taskId)}`;

export function getTask(client, taskId, options) {
  return client.get(task(taskId), options);
}

/** What happened to a task, in order: its visits, moves and facts (`foreman task timeline`). */
export function getTaskTimeline(client, taskId, options) {
  return client.get(`${task(taskId)}/timeline`, options);
}

/** The workflow a task runs through, at the version it started with: `{ task, instance, workflow }`; `instance` is null before it starts. */
export function getTaskWorkflow(client, taskId, options) {
  return client.get(`${task(taskId)}/workflow`, options);
}

/**
 * Change a task's fields. `priority` is sent
 * when given; `dependsOn` (the ids it waits for) only when given, since it
 * can change only before the task starts.
 */
export function updateTask(
  client,
  taskId,
  { title, taskType, description, acceptanceCriteria, restsOn, priority, dependsOn },
  options,
) {
  const body = {};
  if (title !== undefined) body.title = title;
  if (taskType !== undefined) body.task_type = taskType;
  if (description !== undefined) body.description = description || null;
  if (acceptanceCriteria !== undefined) body.acceptance_criteria = acceptanceCriteria || null;
  if (restsOn !== undefined) body.rests_on = restsOn;
  if (priority !== undefined) body.priority = priority;
  if (dependsOn !== undefined) body.depends_on_task_ids = dependsOn;
  return client.patch(task(taskId), body, options);
}

/**
 * Replace a task's overrides (who decides, the model for a step). The whole
 * object is sent; an empty one clears every override.
 */
export function setTaskOverrides(client, taskId, executorOverrides, options) {
  return client.patch(task(taskId), { executor_overrides: executorOverrides }, options);
}

/**
 * Name the task's responsible person (an id or a login), or nobody (`null`):
 * the project's owners. Answers the task as it is after the change.
 */
export function setTaskResponsible(client, taskId, responsible, options) {
  return client.put(`${task(taskId)}/responsible`, { responsible: responsible || null }, options);
}

// The decision a person takes at a human gate (plan or merge approval).

/** Approve the human gate a task is waiting at. */
export function approveTask(client, taskId, options) {
  // `options.version` is what the page showed (the task's `gate_version`
  // token); the approval is refused if it has changed since.
  const { version, ...rest } = options ?? {};
  return client.post(`${task(taskId)}/approve`, version ? { version } : undefined, rest);
}

/** Send a task back from its gate; the note is read by the next agent step. */
export function denyTask(client, taskId, note, options) {
  return client.post(`${task(taskId)}/deny`, { note: note || null }, options);
}

/**
 * Answer the question an agent asked: `option` is the number (from 1) of the
 * option chosen and `text` the person's own words; either, or both.
 */
export function answerTask(client, taskId, { option, text }, options) {
  return client.post(`${task(taskId)}/answer`, { option: option ?? null, text: text || null }, options);
}

// What a person does to a task from its page.

/** Hold a task with a reason until it is unblocked; a running step finishes first. */
export function blockTask(client, taskId, reason, options) {
  return client.post(`${task(taskId)}/block`, { reason }, options);
}

/** Return a blocked task to the queue; `note` is guidance for its next agent step. */
export function unblockTask(client, taskId, note, options) {
  return client.post(`${task(taskId)}/unblock`, { note: note || null }, options);
}

/** Accept a change to frozen files: their content now is what is frozen (all the touched ones without `paths`). */
export function acceptFrozenFiles(client, taskId, paths, expectedHead, options) {
  return client.post(`${task(taskId)}/accept-frozen`, { paths: paths || [], expected_head: expectedHead }, options);
}

/** Mark a task done by hand, saying why; nothing of its workflow runs. */
export function completeTask(client, taskId, reason, options) {
  return client.post(`${task(taskId)}/complete`, { reason }, options);
}

/** Return a done or cancelled task to the queue. */
export function reopenTask(client, taskId, options) {
  return client.post(`${task(taskId)}/reopen`, {}, options);
}

export function cancelTask(client, taskId, options) {
  return client.post(`${task(taskId)}/cancel`, undefined, options);
}

export function deleteTask(client, taskId, options) {
  return client.delete(task(taskId), options);
}

/** Record guidance for the task's next agent step. */
export function sendGuidance(client, taskId, text, options) {
  return client.post(`${task(taskId)}/messages`, { text }, options);
}

/**
 * Record guidance and have the agent step the task is running read it now:
 * the engine stops that step and starts it again with the note. Refused, with
 * the reason, when no agent is running on the task.
 */
export function steerTask(client, taskId, text, options) {
  return client.post(`${task(taskId)}/steer`, { text }, options);
}

// Reads for the task page's tabs (sprint 58, slice 7).

/** The files the task's branch changed against the default branch, with totals. */
export function getTaskChanges(client, taskId, options) {
  return client.get(`${task(taskId)}/changes`, options);
}

/** One changed file's unified diff. */
export function getFileDiff(client, taskId, path, options) {
  return client.get(`${task(taskId)}/changes/diff${queryString({ path })}`, options);
}

/**
 * A document the task rests on, as it was at the commit its entry was named
 * at. The heading tells apart two entries of one path, each with its commit.
 */
export function getTaskDocument(client, taskId, { path, heading }, options) {
  return client.get(`${task(taskId)}/documents${queryString({ path, heading })}`, options);
}

/** What a merge changed in a document the task rests on, since its entry was named. */
export function getTaskDocumentChange(client, taskId, { path, heading }, options) {
  return client.get(`${task(taskId)}/documents/diff${queryString({ path, heading })}`, options);
}

/** Mark one document the task rests on as read at the default branch's commit now. */
export function restampTaskDocument(client, taskId, { path, heading }, options) {
  return client.post(`${task(taskId)}/documents/restamp`, { path, heading: heading || "" }, options);
}

/** Checks as facts (measured by the engine) and claims (reported by an agent). */
export function getTaskChecks(client, taskId, options) {
  return client.get(`${task(taskId)}/checks`, options);
}

/** One page of the task's runs, newest first, as `{ items, total }`. */
export function listTaskRuns(client, taskId, { limit, offset, ...options } = {}) {
  return client
    .get(`${task(taskId)}/runs${queryString({ limit, offset })}`, options)
    .then((payload) => ({ items: payload?.runs ?? [], total: payload?.total ?? 0 }));
}

/** What a run was given (its prompt) and what it did (its transcript). */
/** What a run recorded. With `raw`, the agent's raw stream instead of the events read from it. */
export function getRunOutput(client, runId, { raw = false, ...options } = {}) {
  return client.get(`/runs/${segment(runId)}/output${raw ? "?raw=true" : ""}`, options);
}
