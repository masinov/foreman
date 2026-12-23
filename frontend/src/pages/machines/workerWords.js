import { formatDayTime } from "../../ui/format";
import { whenSet } from "../shared/workWords";

// What a worker does and when it was last heard from, in words.

// A worker calls at least every 50 seconds, working or idle, and its time is
// written at most every 10; one silent for as long as a step may go without a
// renewal (three minutes) is not there.
const NOW_MS = 60_000;
export const NOT_SEEN_MS = 180_000;

const age = (worker, now) => (worker.last_seen_at ? now - new Date(worker.last_seen_at) : null);

/** "now", "2 min ago", "09:12", "4 Dec", "never". */
export function seenWords(worker, now = new Date()) {
  const ms = age(worker, now);
  if (ms === null) return "never";
  if (ms < NOW_MS) return "now";
  if (ms < 60 * NOW_MS) return `${Math.floor(ms / NOW_MS)} min ago`;
  return whenSet(worker.last_seen_at, now);
}

export const WORKER_STATES = { running: "running", idle: "idle", notSeen: "not_seen", notEnrolled: "not_enrolled", removed: "removed" };

export function workerState(worker, now = new Date()) {
  if (worker.revoked_at) return WORKER_STATES.removed;
  if (!worker.enrolled) return WORKER_STATES.notEnrolled;
  const ms = age(worker, now);
  if (ms === null || ms >= NOT_SEEN_MS) return WORKER_STATES.notSeen;
  return worker.step ? WORKER_STATES.running : WORKER_STATES.idle;
}

/** The projects it may serve: named, or every one of them. */
export function servesWords(worker, projectNames) {
  if (!worker.project_ids.length) return "Every project";
  return worker.project_ids.map((id) => projectNames[id] ?? id).join(", ");
}

/** What it last said of updating itself, or nothing. */
export function updateWords(worker) {
  const update = worker.self_update;
  if (!update) return "";
  return [String(update.outcome ?? "").replace(/_/g, " "), formatDayTime(update.at)].filter(Boolean).join(" · ");
}
