import { DECIDERS, PLACES } from "../../api/resources";
import { formatDuration, humanize, plural } from "../../ui/format";
import { BACKEND_NAMES } from "../settings/definitionWords";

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
 * "42 min · 6 waits": how long it kept the project's steps waiting in the
 * active sprint. Empty for none, and where the API does not say.
 */
export function waitedWords(resource) {
  const waited = resource.waited_this_sprint;
  return waited?.waits ? `${formatDuration(waited.seconds)} · ${plural(waited.waits, "wait")}` : "";
}

/** "1st waiting", "2nd waiting", "11th waiting". */
export function turnWords(index) {
  const number = index + 1;
  const teen = number % 100 >= 11 && number % 100 <= 13;
  const ending = teen ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[number % 10] ?? "th");
  return `${number}${ending} waiting`;
}

export function stepWords(entry) {
  const step = entry.step ? humanize(entry.step) : "";
  return entry.kind === "command" ? [step, "one command"].filter(Boolean).join(", ") : step;
}

/** What a resource is, in one line: what was written of it, and where it is. */
export function aboutWords(resource) {
  if (resource.built_in) return "One merge of the project at a time.";
  if (resource.caps_backend) return "How many of its steps run at once on this server, of every project.";
  return [resource.description, resource.location].filter(Boolean).join(" · ");
}
