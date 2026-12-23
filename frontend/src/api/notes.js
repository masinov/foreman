import { queryString, segment } from "./client";

// Notes for whoever works next (ADR-0053 decision 7). Only a person decides one.

/** What a note may be about. */
export const ABOUT = { project: "project", worker: "worker", resource: "resource", backend: "backend" };

export const NOTE_STATES = {
  reported: "reported",
  kept: "kept",
  discarded: "discarded",
  reportedWrong: "reported_wrong",
  ended: "ended",
};

/** The most characters a note has. */
export const NOTE_LIMIT = 500;

const notes = (projectId) => `/projects/${segment(projectId)}/notes`;
const one = (projectId, note) => `${notes(projectId)}/${segment(note)}`;

/** One note of a project, by its id or key, as it is now. */
export function getNote(client, projectId, note, options) {
  return client.get(one(projectId, note), options);
}

/**
 * Every note of a project, those waiting for a person first (one reported
 * wrong, then the reported), then the rest, newest first. Returns `{ notes,
 * canDecide }`: whether the reader may keep, fix, discard and write one.
 */
export async function listNotes(client, projectId, options) {
  const payload = await client.get(notes(projectId), options);
  return { notes: payload?.notes ?? [], canDecide: payload?.can_decide !== false };
}

/**
 * The notes written in any of `projectIds` about one worker or resource, kept
 * first, as steps are given them, then one reported wrong before the others. A project's notes are asked for by their kind
 * of subject; which one it is, is picked here.
 */
export async function listNotesAbout(client, projectIds, { kind, id }, options) {
  const answers = await Promise.all(
    projectIds.map((projectId) => client.get(`${notes(projectId)}${queryString({ about: kind })}`, options)),
  );
  const found = answers.flatMap((payload) => payload?.notes ?? []).filter((note) => note.about?.id === id);
  const order = [NOTE_STATES.kept, NOTE_STATES.reportedWrong, NOTE_STATES.reported];
  const place = (note) => (order.includes(note.state) ? order.indexOf(note.state) : order.length);
  return found.sort((a, b) => place(a) - place(b));
}

/** Write a note, kept from the start. `about` is `project`, or a kind and a name (`worker:box`). Answers `{ note }`. */
export function addNote(client, projectId, { text, about, until, forEveryProject = false }, options) {
  return client.post(notes(projectId), { text, about, until: until || undefined, kept_for_all: forEveryProject }, options);
}

/** Keep a note, or keep it again after it was reported wrong. Answers `{ note }`. */
export function keepNote(client, projectId, note, options) {
  return client.post(`${one(projectId, note)}/keep`, {}, options);
}

/** Discard a note, with a reason. Answers `{ note }`. */
export function discardNote(client, projectId, note, reason, options) {
  return client.post(`${one(projectId, note)}/discard`, { reason }, options);
}

/** File a finding from a note, which then stands until the finding is closed. Answers `{ note, finding }`. */
export function fixNote(client, projectId, note, { severity, title }, options) {
  return client.post(`${one(projectId, note)}/fix`, { severity, title: title || undefined }, options);
}
