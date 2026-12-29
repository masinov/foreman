import { ENGINE_STATES } from "../../api/workspace";
import { humanize } from "../../ui/format";
import { finishedByHand } from "../shared/finishWords";
import { shownCommit } from "../shared/gateVersion";
import { workerSilent } from "../shared/doingWords";
import { resourceWait } from "../shared/resourceWords";
import { whenSet } from "../shared/workWords";

// How a task reads on the sprint page: its stage in words, where it sorts,
// the checks it carries, and which board column it is in. The words are the
// design's (docs/design/dashboard-v7/04, 07); steps come from the project's
// workflow, never from a list here.

const MERGE_APPROVAL = "merge_approval";
const PLAN_APPROVAL = "plan_approval";

/** Groups in the order a person reads a sprint: needs them, moving, waiting, finished. */
export const GROUPS = { needsYou: 0, running: 1, queued: 2, finished: 3 };

export function waitsForMerge(task) {
  return Boolean(task.awaiting_human_gate) && task.gate_policy === MERGE_APPROVAL;
}

/** True when a person has to act before the task moves. */
export function needsPerson(task) {
  return task.status === "blocked" || task.status === "triage";
}

/**
 * What a user's hold on a task says (ADR-0043): `{ tone, word, title }`, or
 * null. A block above (on the sprint or the workspace) reads "Blocked"; a
 * Block waiting for the running step to end, "Blocking"; a pause, "Pausing"
 * or "Stopping" while the step still runs, then "Paused" or "Stopped". Who,
 * why and when are the title.
 */
export function holdStage(task) {
  const hold = task.hold;
  if (!hold) return null;
  const when = whenSet(hold.at);
  const who = [hold.by ? `by ${hold.by}` : "", when ? `at ${when}` : ""].filter(Boolean).join(" ");
  if (hold.kind === "block") {
    return { tone: "failed", word: "Blocked", title: `The ${hold.scope} is blocked: ${hold.reason}` };
  }
  if (hold.kind === "blocking") {
    return {
      tone: task.step_running ? "running" : "failed",
      word: task.step_running ? "Blocking" : "Blocked",
      title: `Blocked when its step ends: ${hold.reason}`,
    };
  }
  const stopped = hold.mode === "now";
  if (task.step_running) {
    return { tone: "running", word: stopped ? "Stopping" : "Pausing", title: `${stopped ? "Stopped" : "Paused"} ${who}`.trim() };
  }
  return {
    tone: "idle",
    word: stopped ? "Stopped" : "Paused",
    title: stopped ? `Stopped ${who}; the cut step runs again on Resume.` : `Paused ${who}`.trim(),
  };
}

/**
 * Why a task not started waits while the engine is about to restart onto newer
 * code, as the engine recorded it ("The engine starts nothing more until
 * FOR-358 ends and it restarts onto new code."), or "" when that is not why.
 */
export function restartWait(task) {
  const wait = task.start_wait;
  if (task.status !== "todo" || wait?.reason !== "new_code") return "";
  return `${wait.words.charAt(0).toUpperCase()}${wait.words.slice(1)}.`;
}

/**
 * What a task is doing: `{ tone, status, step, wait, title, group }`, before
 * it is put into one line (`stageOf`). `step` is true where the task is under
 * way at one; `after` is what a task not started waits for, `how` how a
 * person finished it.
 */
function readStage(task, engine) {
  const held = holdStage(task);
  const holding = (group) => ({ tone: held.tone, status: held.word, title: held.title, step: true, group });
  if (task.status === "blocked") {
    if (held && (task.awaiting_human_gate || task.blocked_kind === "question")) return holding(GROUPS.needsYou);
    if (task.awaiting_human_gate) {
      const status =
        task.gate_policy === MERGE_APPROVAL
          ? "Waiting for merge approval"
          : task.gate_policy === PLAN_APPROVAL
            ? "Waiting for plan approval"
            : "Waiting for approval";
      return { tone: "attention", status, group: GROUPS.needsYou };
    }
    if (task.blocked_kind === "question") return { tone: "attention", status: "Waiting for an answer", group: GROUPS.needsYou };
    return { tone: "failed", status: "Blocked", step: true, group: GROUPS.needsYou };
  }
  if (task.status === "triage") {
    // In the backlog a request waits for a person only where Foreman would
    // otherwise start it (ADR-0028); elsewhere it is backlog work like any other.
    if (task.in_backlog) {
      return task.foreman_starts_backlog_work
        ? { tone: "attention", status: "A request, not accepted", group: GROUPS.needsYou }
        : { tone: "idle", status: "In the backlog", group: GROUPS.queued };
    }
    return { tone: "attention", status: "Waiting to be accepted", group: GROUPS.needsYou };
  }
  if (task.status === "in_progress") {
    if (held) return holding(GROUPS.running);
    // A step that waits for its resources has not begun, whatever the engine is on.
    const wait = task.step_running ? null : resourceWait(task.waits_for_resources);
    if (wait) return { tone: "idle", status: "Waiting", step: true, wait, title: wait.text, group: GROUPS.running };
    // Sent to a worker that has not taken it, or on one that is not heard from.
    if (task.running?.queued) return { tone: "idle", status: "Waiting", step: true, group: GROUPS.running };
    if (workerSilent(task.running)) return { tone: "failed", status: "Stopped", step: true, group: GROUPS.running };
    const onIt = engine?.task_id === task.id;
    if (task.step_running || (onIt && engine.state === ENGINE_STATES.running)) {
      return { tone: "running", status: "Running", step: true, group: GROUPS.running };
    }
    if (task.run_next) return { tone: "idle", status: "Runs next", step: true, group: GROUPS.running };
    const after = engine?.task_key || engine?.task_id;
    const noWorker = engine && engine.state !== ENGINE_STATES.running;
    return {
      tone: "idle",
      status: "Waiting",
      step: true,
      title: noWorker ? "No worker runs this project." : after ? `Foreman runs it after ${after}` : "",
      group: GROUPS.running,
    };
  }
  if (task.status === "done") {
    // A person who finished it by hand is named, and how, on hover.
    const hand = finishedByHand(task);
    if (!hand) return { tone: "passed", status: "Done", group: GROUPS.finished };
    const why = String(task.finished.reason || "").trim();
    return { tone: "passed", status: "Done", how: hand.how, title: why ? `${hand.sentence} ${why}` : hand.sentence, group: GROUPS.finished };
  }
  if (task.status === "cancelled") return { tone: "idle", status: "Cancelled", group: GROUPS.finished };
  // In the backlog nothing is queued: it runs once it is in a sprint.
  if (task.in_backlog) return { tone: "idle", status: "In the backlog", group: GROUPS.queued };
  if (held) return { tone: held.tone, status: held.word, title: held.title, group: GROUPS.queued };
  if (task.run_next) return { tone: "idle", status: "Runs next", group: GROUPS.queued };
  const waits = task.waits_for ?? [];
  if (waits.length) {
    return {
      tone: "idle",
      status: "Waiting",
      after: waits[0],
      title: `Starts when ${waits.join(", ")} ${waits.length === 1 ? "is" : "are"} done.`,
      group: GROUPS.queued,
    };
  }
  const restart = restartWait(task);
  if (restart) return { tone: "idle", status: "Waiting", after: "engine restart", title: restart, group: GROUPS.queued };
  return { tone: "idle", status: "Queued", group: GROUPS.queued };
}

/** The step a task under way is at, as Activity and the board name it: "Merge approval". Empty for any other task. */
function stepOf(task) {
  const underWay = task.status === "in_progress" || task.status === "blocked";
  return underWay && task.workflow_current_step ? humanize(task.workflow_current_step) : "";
}

/**
 * How a task reads: `{ tone, word, status, step, wait, title, group }`.
 *
 * `word` says all of it in one line, where there is one place for it (a task's
 * Overview, the side bar): "Running at Develop", "Waiting for FOR-65". Where the
 * step has a place of its own (the sprint's list and board), `status` is the
 * status without it ("Running", "Waiting for FOR-65") and `step` the step,
 * empty where the status names it ("Waiting for merge approval").
 *
 * A user's hold says so first (`holdStage`, ADR-0043). A task part-way
 * through its workflow is "Running" while a step of it runs; a task a person
 * asked to run next says "Runs next" until it starts; otherwise it is
 * "Waiting" for its turn (`title` says after which task, or that no worker
 * runs the project; `engine` is the project's worker from the workspace).
 * `wait` is the resource its step waits for (`resourceWait`), to be shown and
 * not only on hover.
 * A task not started that waits for another reads "Waiting for FOR-65"; one
 * held only by the engine's restart onto newer code, "Waiting for engine restart".
 */
export function stageOf(task, engine = null) {
  const { status, step: atStep = false, after = "", how = "", wait = null, ...rest } = readStage(task, engine);
  const at = stepOf(task);
  // "Waiting for merge approval" names its step already.
  const step = status.toLowerCase().endsWith(` ${at.toLowerCase()}`) ? "" : at;
  const said = after ? `${status} for ${after}` : how ? `${status}, ${how}` : status;
  return {
    ...rest,
    word: atStep && step ? `${said} at ${step}` : said,
    status: said,
    step,
    wait,
  };
}

/** Waiting for a person, running, queued in run order, then finished. The API lists tasks in run order. */
export function orderTasks(tasks) {
  return tasks
    .map((task, index) => ({ task, index, group: stageOf(task).group }))
    .sort((a, b) => a.group - b.group || a.index - b.index)
    .map((entry) => entry.task);
}

/** The state of a task under way as its row and its card say it: "Needs you" for what waits for a person. */
export function stateOf(task, engine = null) {
  const stage = stageOf(task, engine);
  const needsYou = stage.group === GROUPS.needsYou && !task.hold;
  return { ...stage, needsYou, tone: needsYou ? "attention" : stage.tone, word: needsYou ? "Needs you" : stage.status };
}

const FINISHED_AT = (task) => task.finished?.at ?? "";

/** Done tasks, the latest first. */
const latestFirst = (tasks) => [...tasks].sort((a, b) => FINISHED_AT(b).localeCompare(FINISHED_AT(a)));

/**
 * The parts of the sprint's list: what is under way (what runs first, what waits
 * for a person last), what is to do in the order it runs, what is done, the
 * latest first, and what was cancelled.
 */
export function listParts(tasks, engine = null) {
  const underWay = tasks
    .filter((task) => task.status === "in_progress" || task.status === "blocked")
    .map((task, index) => ({ task, index, at: { running: 0, idle: 1 }[stateOf(task, engine).tone] ?? 2 }))
    .sort((a, b) => a.at - b.at || a.index - b.index)
    .map((entry) => entry.task);
  return {
    underWay,
    toDo: tasks.filter((task) => task.status === "todo" || task.status === "triage"),
    done: latestFirst(tasks.filter((task) => task.status === "done")),
    cancelled: tasks.filter((task) => task.status === "cancelled"),
  };
}

const GOOD_REVIEWS = new Set(["approve", "approved", "pass", "passed"]);

/**
 * The checks a task carries, from its completion evidence: `[{ key, tone,
 * text }]` for tests and review, and the commit as `commit`. Checks that did
 * not run are left out.
 */
export function checksOf(task) {
  const checks = task.checks;
  const parts = [];
  if (checks?.tests === "passed") parts.push({ key: "tests", tone: "passed", text: "tests" });
  else if (checks?.tests === "failed") parts.push({ key: "tests", tone: "failed", text: "tests failed" });
  else if (checks?.tests === "stale") parts.push({ key: "tests", tone: "attention", text: "tests stale" });
  else if (checks?.tests === "uncommitted") parts.push({ key: "tests", tone: "attention", text: "tests not of the commit" });
  if (checks?.review) {
    parts.push(
      GOOD_REVIEWS.has(checks.review)
        ? { key: "review", tone: "passed", text: "review" }
        : { key: "review", tone: "attention", text: `review ${humanize(checks.review).toLowerCase()}` },
    );
  }
  // A task at the merge gate shows the commit an Approve names: the one its
  // checks ran on, else the branch's head.
  const commit = waitsForMerge(task) ? shownCommit(checks?.commit, task.gate_version) : (checks?.commit ?? null);
  return { parts, commit };
}

/** The version a row's Approve names: the commit the row shows (`checksOf`). */
export function approvalVersion(task) {
  return checksOf(task).commit;
}

/**
 * The board's columns: To do first, one per step of the workflow, Done
 * last. The workflow's own closing step (the one that marks a task done) is
 * the Done column, so it is not repeated. Tasks that are running at a step the
 * workflow does not list go in a last column, "Elsewhere", shown only then.
 *
 * Returns `[{ key, label, tasks, waiting }]`, `waiting` how many of them wait for a person.
 */
export function boardColumns(tasks, workflow) {
  const steps = (workflow?.steps ?? []).filter((step) => step.role !== "_builtin:mark_done");
  const byKey = new Map([["queued", []]]);
  for (const step of steps) byKey.set(`step:${step.id}`, []);
  byKey.set("done", []);
  const elsewhere = [];

  for (const task of tasks) {
    if (task.status === "todo" || task.status === "triage") byKey.get("queued").push(task);
    else if (task.status === "done") byKey.get("done").push(task);
    else if (task.status === "in_progress" || task.status === "blocked") {
      const column = byKey.get(`step:${task.workflow_current_step}`);
      (column ?? elsewhere).push(task);
    }
  }

  const columns = [
    { key: "queued", label: "To do", tasks: byKey.get("queued") },
    ...steps.map((step) => ({ key: `step:${step.id}`, label: humanize(step.id), tasks: byKey.get(`step:${step.id}`) })),
  ];
  if (elsewhere.length > 0) columns.push({ key: "elsewhere", label: "Elsewhere", tasks: elsewhere });
  columns.push({ key: "done", label: "Done", tasks: latestFirst(byKey.get("done")) });
  return columns.map((column) => ({ ...column, waiting: column.tasks.filter(needsPerson).length }));
}
