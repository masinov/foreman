import { formatDay, humanize, plural, upperFirst } from "../../ui/format";

// The state of a sprint's work (ADR-0043 §6), the same on every page that shows
// it: a word ("Working"), its detail for a hover or a tap (which task and step,
// who, why and since when), and the two as one line where a list has the room
// for it ("Working on FOR-392 Develop, no worker"). No name is in the word or
// the line; parts are parted by commas, as a sentence's are.

const clockFormat = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });

/** "14:02" on the day it was set, "24 Nov" after it. */
export function whenSet(timestamp, now = new Date()) {
  if (!timestamp) return "";
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return "";
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  return sameDay ? clockFormat.format(date) : formatDay(timestamp, now);
}

function step(name) {
  return name ? humanize(name) : "";
}

/** The task a step of which runs, and the step: "FOR-392 Develop". */
const where = (work) => [work.task_key, step(work.step)].filter(Boolean).join(" ");

function joined(...parts) {
  return parts.filter(Boolean).join(", ");
}

/** "Paused since 14:02". */
const since = (word, at) => (at ? `${word} since ${at}` : word);

/** "Blocked by ana: the test machine is down". */
const because = (what, why) => (why ? `${what}: ${why}` : what);

/** "by ana since 14:02", as far as it is known. */
const byAndSince = (work, at) => [work.by ? `by ${work.by}` : "", at ? `since ${at}` : ""].filter(Boolean).join(" ");

/** The state's word, its line and its detail, by the state the API gives it. */
const STATES = {
  blocked: (work, at) => ({
    tone: "failed",
    text: work.scope === "workspace" ? "Workspace blocked" : "Blocked",
    line: work.scope === "workspace" ? "Workspace blocked" : work.ready_to_finish ? "Blocked, ready to finish" : since("Blocked", at),
    detail: [because(`Blocked ${byAndSince(work, at)}`.trim(), work.reason), work.ready_to_finish ? "Every task is done or cancelled." : ""],
  }),
  stopping: (work) => ({ tone: "running", text: "Stopping", line: `Stopping ${step(work.step)}`.trim(), detail: [where(work)] }),
  pausing: (work) => ({
    tone: "running",
    text: "Pausing",
    line: joined("Pausing", work.step ? `${step(work.step)} finishing` : ""),
    detail: [`${where(work) || "The running step"} finishes first`],
  }),
  stopped: (work, at) => ({
    tone: "idle",
    text: "Stopped",
    line: since("Stopped", at),
    detail: [`Stopped ${byAndSince(work, at)}`.trim() + "; the cut step runs again on Resume"],
  }),
  paused: (work, at) => ({ tone: "idle", text: "Paused", line: since("Paused", at), detail: [`Paused ${byAndSince(work, at)}`.trim()] }),
  working: (work) => {
    const paused = work.paused ? `${work.paused} paused` : "";
    return {
      tone: "running",
      text: "Working",
      line: joined(where(work) ? `Working on ${where(work)}` : "Working", paused),
      detail: [joined(where(work), paused)],
    };
  },
  some_paused: (work) => ({ tone: "idle", text: `${work.paused} paused` }),
  ready_to_finish: () => ({ tone: "attention", text: "Ready to finish", detail: ["Every task is done or cancelled."] }),
  // A stored role or workflow keeps the project from running anything.
  unusable_definitions: (work) => {
    const kinds = [...new Set((work.unusable?.definitions ?? []).map((entry) => entry.kind))];
    const why = `a ${kinds.join(" and a ") || "definition"} cannot be used`;
    return { tone: "attention", text: "Held", line: `Held: ${why}`, detail: [work.unusable?.message || upperFirst(why)] };
  },
  // The project spent what it may in a day while the manager is in charge of it.
  day_limit: (work) => ({
    tone: "attention",
    text: "Held",
    line: "Held: today's spending limit is reached",
    detail: [work.day_limit?.message || "Today's spending limit is reached"],
  }),
  waiting: () => ({ tone: "idle", text: "Waiting" }),
  not_started: () => ({ tone: "idle", text: "Not started" }),
};

/**
 * `{ tone, text, line, detail }` for a sprint's `work` (the API's status line),
 * or for no active sprint (`null`). `text` is the state in a word, `detail` what
 * a hover or a tap adds to it, and `line` the state in one line for a list.
 * Without a worker nothing goes on, whatever the state: that is the word then,
 * and it has not the blue of what runs.
 */
export function workWords(work, now = new Date()) {
  const state = STATES[work?.state] ?? STATES.not_started;
  const { tone, text, line = text, detail = [] } = state(work, whenSet(work?.at, now));
  const sentences = detail.filter(Boolean);
  if (!work?.no_worker) return { tone, text, line, detail: sentences.join(" ") };
  const before = [text, ...sentences].map((words) => words.replace(/\.$/, "")).join(". ");
  return { tone: "attention", text: "No worker", line: joined(line, "no worker"), detail: `${before}. No worker runs this project.` };
}

/**
 * The state of every project's work together, for the workspace's page:
 * `{ tone, text, detail }`. "Working", with how many tasks in how many projects,
 * or what holds for all of them when nothing runs.
 */
export function workspaceWorkWords(projects, block, now = new Date()) {
  if (block) return { tone: "failed", text: "Blocked", detail: because(`Blocked ${byAndSince(block, whenSet(block.at, now))}`.trim(), block.reason) };
  const works = (projects ?? []).map((project) => project.work).filter(Boolean);
  const running = works.filter((work) => work.step_running);
  const paused = works.reduce((sum, work) => sum + (work.paused ?? 0), 0);
  if (running.length) {
    const tasks = running.reduce((sum, work) => sum + (work.running ?? 1), 0);
    return {
      tone: "running",
      text: "Working",
      detail: joined(`${plural(tasks, "task")} in ${plural(running.length, "project")}`, paused ? `${paused} paused` : ""),
    };
  }
  if (paused) return { tone: "idle", text: `${paused} paused`, detail: "" };
  const waits = works.some((work) => work.state !== "not_started" && work.state !== "ready_to_finish");
  return { tone: "idle", text: waits ? "Waiting" : "Nothing running", detail: "" };
}

/** Which controls apply to a sprint's work: Pause, Stop, Resume, Block, Unblock. */
export function workControls(work, { planned = false } = {}) {
  const blocked = work?.state === "blocked";
  const blockedHere = blocked && work?.scope === "sprint";
  const paused = work?.paused ?? 0;
  const unfinished = work?.unfinished ?? 0;
  return {
    pause: !blocked && unfinished - paused > 0,
    stop: Boolean(work?.step_running) && work?.state !== "stopping" && !work?.stopping,
    resume: paused > 0 && !blocked,
    block: !blocked && (planned || work?.state !== "ready_to_finish"),
    unblock: blockedHere,
  };
}

/** A toast for what a Pause, Stop or Resume changed, by task key. */
export function changedSentence(verb, keys = []) {
  if (!keys.length) return `${verb}.`;
  const shown = keys.slice(0, 3);
  const more = keys.length - shown.length;
  const list = shown.length === 1 ? shown[0] : `${shown.slice(0, -1).join(", ")} and ${shown[shown.length - 1]}`;
  return more > 0 ? `${verb} ${shown.join(", ")} and ${more} more.` : `${verb} ${list}.`;
}
