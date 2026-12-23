import { ABOUT, NOTE_STATES } from "../../api/notes";
import { formatDay, humanize, plural } from "../../ui/format";
import { BACKEND_NAMES } from "../settings/definitionWords";

/** Whether a note still stands or waits: neither discarded nor ended. */
export function isStanding(note) {
  return note.state !== NOTE_STATES.discarded && note.state !== NOTE_STATES.ended;
}

// A note in words (docs/design/navigation-draft/README.md, "Notes"): reported
// or kept is told apart by a word and a mark, never by colour alone.

/** `{ kept, text }`: its state and, for a kept one, who keeps it. */
export function noteState(note) {
  if (note.state === NOTE_STATES.kept) return { kept: true, text: note.kept_by ? `Kept by ${note.kept_by}` : "Kept" };
  if (note.state === NOTE_STATES.reportedWrong) return { kept: false, text: "Reported wrong · hidden from steps until you decide" };
  if (note.state === NOTE_STATES.discarded) return { kept: false, text: note.discarded?.by ? `Discarded by ${note.discarded.by}` : "Discarded" };
  if (note.state === NOTE_STATES.ended) return { kept: false, text: "Ended" };
  return { kept: false, text: "Reported by an agent · not kept" };
}

/**
 * The last day a note stands. One that ends "until 12 Dec" ends as the next
 * day begins (UTC), so the day it names is the one before that midnight.
 */
export function lastDay(endsAt) {
  const end = new Date(endsAt);
  if (Number.isNaN(end.getTime())) return "";
  return formatDay(`${new Date(end.getTime() - 1).toISOString().slice(0, 10)}T12:00:00`);
}

/** Who wrote it, without the task: "Developer", or the person. */
export function writerWords(note) {
  const by = note.written_by ?? {};
  return by.person || (by.role_id ? humanize(by.role_id) : "an agent");
}

/** Whom it is given to: this project only, others too, or every project. */
export function reachWords(note, projectNames) {
  if (![ABOUT.worker, ABOUT.resource, ABOUT.backend].includes(note.about?.kind)) return "";
  if (note.kept_for_all) return "for every project";
  const own = projectNames[note.project_id] ?? note.project_id;
  if (note.kept_for?.length) return `for ${[own, ...note.kept_for.map((id) => projectNames[id] ?? id)].join(", ")}`;
  return `for ${own} only`;
}

/** What binds a note to a step, by what it is about: "that hold it". */
const STEPS_OF = {
  [ABOUT.worker]: (note) => ` on ${note.about.name ?? "it"}`,
  [ABOUT.resource]: () => " that hold it",
  [ABOUT.backend]: (note) => ` that run on ${backendName(note.about.id)}`,
};

export function backendName(id) {
  return BACKEND_NAMES[id] ?? id;
}

/**
 * Which steps it is given to, where a project's notes of every kind are listed:
 * "for this project’s steps that hold it". `onlyKept` is a project whose steps
 * are given no reported note (`note_acceptance`).
 */
export function stepsWords(note, projectNames, { onlyKept = false } = {}) {
  // One reported wrong says in its state that no step sees it.
  if (!isStanding(note) || note.state === NOTE_STATES.reportedWrong) return "";
  let whose = "this project’s steps";
  if (note.kept_for_all) whose = "every project’s steps";
  else if (note.kept_for?.length) whose = `the steps of this project and ${note.kept_for.map((id) => projectNames[id] ?? id).join(", ")}`;
  const until = onlyKept && note.state !== NOTE_STATES.kept ? ", once it is kept" : "";
  return `for ${whose}${STEPS_OF[note.about?.kind]?.(note) ?? ""}${until}`;
}

export function givenWords(note) {
  return note.given_to?.count ? `given to ${plural(note.given_to.count, "step")}` : "given to no step yet";
}
