import { ENGINE_STATES } from "../../api/workspace";
import { formatSince, humanize, upperFirst } from "../../ui/format";
import { NOT_SEEN_MS } from "../machines/workerWords";
import { backendName, EVERY_BACKEND, resourceWait } from "./resourceWords";
import { whenSet } from "./workWords";

// What a task does now or waits for, in one line: the second line of a row under
// way, the end of a queued one and the line of a card on the board. Every kind of
// wait the engine records has its words here (doingWords.test.js has them all).

/** The first line of an agent's words, without the marks they are formatted with. */
function firstLine(text) {
  const line = String(text ?? "").split("\n").find((part) => part.trim()) ?? "";
  return line.replace(/[`*#]/g, "").trim();
}

/** What a running step did last: "editing src/tickets/layout.ts", or the agent's own words. */
function lastWords(last) {
  if (!last) return "";
  return last.path ? `editing ${last.path}` : firstLine(last.text);
}

/** Whether the worker a step runs on has been silent for longer than a step may be. */
export function workerSilent(running, now = new Date()) {
  return Boolean(running?.worker_seen_at) && now - new Date(running.worker_seen_at) >= NOT_SEEN_MS;
}

/** "FOR-1", "FOR-1 or FOR-2", "one of 5 tasks": whichever of them ends first. */
function anyOf(keys) {
  if (keys.length > 3) return `one of ${keys.length} tasks`;
  return keys.length > 1 ? `${keys.slice(0, -1).join(", ")} or ${keys[keys.length - 1]}` : keys[0];
}

/** "FOR-1", "FOR-1 and FOR-2", "FOR-1 and 4 others": all of them. */
function allOf(keys) {
  if (keys.length > 3) return `${keys[0]} and ${keys.length - 1} others`;
  return keys.length > 1 ? `${keys.slice(0, -1).join(", ")} and ${keys[keys.length - 1]}` : keys[0];
}

/** Why the engine passed over a task that could start, by the reason it recorded (domain/start_waits.py). */
const START_WAITS = {
  places_taken: (keys) => (keys.length ? `after ${anyOf(keys)}` : "for a free place"),
  depends_on: (keys) => `after ${allOf(keys)}`,
  overlaps: (keys) => `after ${allOf(keys)}, same files`,
  alone: (keys) => `after ${allOf(keys)}, not beside ${keys.length > 1 ? "them" : "it"}`,
  queue_held: (keys) => `after ${allOf(keys)}, which ${keys.length > 1 ? "hold" : "holds"} the queue`,
  new_code: (keys) => (keys.length ? `after ${allOf(keys)} and a restart` : "for a restart onto new code"),
};

function startWaitWords(wait) {
  if (!wait) return "";
  const keys = wait.waits_for ?? [];
  const words = START_WAITS[wait.reason];
  return words && (keys.length || wait.reason === "places_taken" || wait.reason === "new_code") ? words(keys) : wait.words || "";
}

/** A person's pause, stop or block (ADR-0043), with who, when and why. */
function holdWords(hold, now) {
  if (hold.kind === "block") return `the ${hold.scope} is blocked: ${firstLine(hold.reason)}`;
  if (hold.kind === "blocking") return `blocked when its step ends: ${firstLine(hold.reason)}`;
  const at = whenSet(hold.at, now);
  return [hold.mode === "now" ? "stopped" : "paused", hold.by ? `by ${hold.by}` : "", at ? `at ${at}` : ""].filter(Boolean).join(" ");
}

const usageWords = (wait, now) => {
  const until = whenSet(wait.until, now);
  const usage = wait.backend === EVERY_BACKEND ? "usage of every backend" : `${backendName(wait.backend)} usage`;
  return `for ${usage}${until ? `, until ${until}` : ""}`;
};

const GATES = { merge_approval: "waits for merge approval", plan_approval: "waits for plan approval" };

/** What a step under way that has not begun, or whose worker is silent, waits for. */
function stepWait({ running }, now) {
  if (!running) return "";
  if (running.queued) return `for ${running.queued.worker ?? "a worker"} to take it`;
  return workerSilent(running, now) ? `${running.worker} has not answered since ${whenSet(running.worker_seen_at, now)}` : "";
}

/**
 * What a task waits for, in one line without its step: "after FOR-381's test
 * run", "for Claude Code usage, until 14:30", "asked a question". Empty for one
 * that waits for nothing. `engine` is the project's worker from the workspace.
 */
export function waitWords(task, engine = null, now = new Date()) {
  const { hold } = task;
  if (task.status === "triage") return "waits to be accepted";
  if (task.status === "blocked") {
    if (hold && (task.awaiting_human_gate || task.blocked_kind === "question")) return holdWords(hold, now);
    if (task.awaiting_human_gate) return GATES[task.gate_policy] ?? "waits for approval";
    if (task.blocked_kind === "question") return "asked a question";
    const why = firstLine(task.blocked_reason);
    return why ? `blocked: ${why}` : "blocked";
  }
  if (task.status !== "todo" && task.status !== "in_progress") return "";
  if (task.running) return stepWait(task, now);
  if (hold) return holdWords(hold, now);
  const resources = resourceWait(task.waits_for_resources, now);
  if (resources) return resources.words;
  if (task.run_next) return "runs next";
  if (task.status === "todo" && task.waits_for?.length) return `after ${allOf(task.waits_for)}`;
  if (task.waits_for_backend) return usageWords(task.waits_for_backend, now);
  if (task.status === "todo") return startWaitWords(task.start_wait);
  if (task.step_running) return "";
  if (engine && engine.state !== ENGINE_STATES.running) return "no worker runs this project";
  const other = engine && engine.task_id !== task.id && engine.task_key !== task.task_key ? engine.task_key : "";
  return other ? `after ${other}` : "";
}

/** What a command of a running step's agent waits for, under a resource, while the step goes on. */
function commandWait(task, now) {
  const command = resourceWait(task.command_waits_for_resources, now);
  return command ? `a command waits ${command.words}` : "";
}

/** What a task does now or waits for, without its step: "editing src/seats.ts", "after FOR-381's test run". */
export function nowWords(task, engine = null, now = new Date()) {
  const waits = waitWords(task, engine, now);
  if (waits || !task.running) return waits;
  return commandWait(task, now) || lastWords(task.running.last);
}

/** The step a task under way is at and what it does there or waits for: "Test, after FOR-381's test run". */
export function doingWords(task, engine = null, now = new Date()) {
  const step = task.workflow_current_step ? humanize(task.workflow_current_step) : "";
  const doing = nowWords(task, engine, now);
  // "Waits for merge approval" names its step.
  return upperFirst([step && doing.toLowerCase().endsWith(step.toLowerCase()) ? "" : step, doing].filter(Boolean).join(", "));
}

/** Since when a task under way runs its step or waits. */
export function sinceOf(task) {
  if (task.running) return task.running.queued?.since ?? task.running.started_at;
  return task.waits_for_resources?.asked_at ?? task.waits_since;
}

/** The machine a task's step runs on; a step no worker has taken yet runs on none. */
export function machineOf(task) {
  if (!task.running || task.running.queued) return "";
  return task.running.worker ?? "This server";
}

/** "for 8 min", "for less than a minute", and from a day on "since yesterday", "since 11 Nov". */
function howLong(timestamp, now) {
  const words = formatSince(timestamp, now);
  if (!words) return "";
  if (words === "now") return "for less than a minute";
  if (/(min|h)$/.test(words)) return `for ${words}`;
  return `since ${words === "Yesterday" ? "yesterday" : words}`;
}

/**
 * Where a task runs, as the line under its title says it: "FOR-381, in Test for
 * 8 min on This server", with what the step waits for where it does not go on.
 */
export function runningWords(task, now = new Date()) {
  const step = task.workflow_current_step ? `in ${humanize(task.workflow_current_step)}` : "";
  const machine = machineOf(task);
  const place = [step, howLong(sinceOf(task), now), machine ? `on ${machine}` : ""].filter(Boolean).join(" ");
  const wait = stepWait(task, now);
  return [task.task_key, place, task.running?.queued ? `waits ${wait}` : wait || commandWait(task, now)].filter(Boolean).join(", ");
}

// What Foreman's own steps do, which say nothing themselves.
const AT_WORK = {
  "_builtin:run_tests": "Running the project's tests.",
  "_builtin:merge": "Merging the task's branch.",
  "_builtin:command": "Running the step's command.",
};

/** What a running step does while its agent has said nothing: the file it wrote last, or what such a step is for. */
export function stepDoing(task) {
  const { running } = task;
  if (!running || running.queued) return "";
  if (running.last?.path) return `${upperFirst(lastWords(running.last))}.`;
  if (AT_WORK[running.role]) return AT_WORK[running.role];
  return running.role && !running.role.startsWith("_builtin:") ? `The ${humanize(running.role).toLowerCase()} has not said anything yet.` : "";
}
