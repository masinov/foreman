import { DECIDERS, PLACES } from "../../api/resources";
import { formatDuration, humanize, ordinal, plural } from "../../ui/format";
import { BACKEND_NAMES } from "../settings/definitionWords";
import { whenSet } from "./workWords";

// A resource in words, the same on a project's Resources and on the
// workspace's (docs/design/navigation-draft/06, 07 and 14).

/** "Merge", "Claude Code steps", or the name it was given. */
export function resourceTitle(resource) {
  if (resource.built_in) return "Merge";
  if (resource.caps_backend) return `${BACKEND_NAMES[resource.caps_backend] ?? resource.caps_backend} steps`;
  return resource.name;
}

/** The API's words at the start of a line: "Not known". */
export function upperFirst(words) {
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** Whether its title is the name a person gave it, which is set as a name. */
export function isNamed(resource) {
  return !resource.built_in && !resource.caps_backend;
}

export function whereWords(resource) {
  if (resource.place === PLACES.project) return "This project";
  if (resource.place === PLACES.worker) return `Worker ${resource.worker_name ?? "no longer there"}`;
  return "Server";
}

export function decidedWords(resource) {
  if (resource.decided_by === DECIDERS.foreman) return "Foreman";
  if (resource.decided_by === DECIDERS.manager) return `A manager outside (${resource.manager})`;
  return "Nobody (recorded only)";
}

/** How many may hold it: a number, or why there is none. `counted` says which. */
export function atOnce(resource) {
  if (resource.decided_by === DECIDERS.foreman) return { counted: true, text: String(resource.holders) };
  return { counted: false, text: resource.decided_by === DECIDERS.manager ? "not counted" : "any" };
}

/** What stands for nobody holding it: free where Foreman counts, unknown where it does not. */
export function freeWords(resource) {
  return resource.decided_by === DECIDERS.foreman ? "Free" : "Not recorded";
}

/**
 * "42 min in 6 waits": how long it kept the project's steps waiting in the
 * active sprint. Empty for none, and where the API does not say.
 */
export function waitedWords(resource) {
  const waited = resource.waited_this_sprint;
  return waited?.waits ? `${formatDuration(waited.seconds)} in ${plural(waited.waits, "wait")}` : "";
}

/** "1st waiting", "2nd waiting", "11th waiting". */
export function turnWords(index) {
  return `${ordinal(index + 1)} waiting`;
}

export function stepWords(entry) {
  const step = entry.step ? humanize(entry.step) : "";
  return entry.kind === "command" ? [step, "one command"].filter(Boolean).join(", ") : step;
}

/** What a resource is, in one line: what was written of it, and where it is. */
export function aboutWords(resource) {
  if (resource.built_in) return "One merge of the project at a time.";
  if (resource.caps_backend) return "How many of its steps run at once on this server, of every project.";
  return [resource.description, resource.location].filter(Boolean).join(", ");
}

/** What the worker records when the spent window named no backend. */
export const EVERY_BACKEND = "every backend";

/** "Claude Code", "Codex", "Antigravity (agy)", "Every backend", or the name as recorded. */
export function backendName(backend) {
  if (backend === EVERY_BACKEND) return "Every backend";
  return BACKEND_NAMES[backend] ?? backend;
}

const STEPS_OF = "steps.";

/** The name of a resource a step waits for, as the resource's own page heads it. */
function waitedName({ name, place, cap }) {
  if (cap && name.startsWith(STEPS_OF)) {
    const backend = name.slice(STEPS_OF.length);
    return resourceTitle({ caps_backend: backend });
  }
  return name === "merge" && place === PLACES.project ? resourceTitle({ built_in: true }) : name;
}

const TASK_KEY = /^[A-Z][A-Z0-9]*-\d+$/;

/**
 * What a step waits for, of one resource: another's merge, test run or agent
 * step where that is what holds it, else who has the resource. Any one of
 * several holders gives it back.
 */
function waitedFor(item) {
  const name = waitedName(item);
  const holders = item.held_by ?? [];
  if (!holders.length) return `for its turn for ${name}`;
  const keys = holders.every((holder) => TASK_KEY.test(holder));
  const who = (each) => (holders.length > 1 ? `${holders.slice(0, -1).map(each).join(", ")} or ${each(holders[holders.length - 1])}` : each(holders[0]));
  const theirs = who((holder) => `${holder}'s`);
  if (keys && item.cap) return `after ${theirs} ${name.replace(/ steps$/, " step")}`;
  if (keys && name === resourceTitle({ built_in: true })) return `after ${theirs} merge`;
  const has = `${who((holder) => holder)}, which ${holders.length > 1 ? "have" : "has"} ${name}`;
  return keys && item.test_run ? `after ${theirs} test run (${name})` : `after ${has}`;
}

/**
 * Why a step waits for its resources, from the API's `waits_for_resources`:
 * `{ words, text, title }`, or null when it waits for none. `words` is what it
 * waits for: "after FOR-258, which has staging", "after FOR-381's merge";
 * `text` adds since when. `title` says how many may hold a backend's steps.
 */
export function resourceWait(wait, now = new Date()) {
  if (!wait?.waits_for?.length) return null;
  const words = wait.waits_for.map(waitedFor).join("; ");
  const since = whenSet(wait.asked_at, now);
  const caps = wait.waits_for.map((item) => item.cap).filter(Boolean);
  return {
    words,
    text: upperFirst([words, since ? `since ${since}` : ""].filter(Boolean).join(", ")),
    title: [since ? `The step has waited since ${since}.` : "The step waits.", ...caps.map((cap) => `${cap}.`)].join(" "),
  };
}
