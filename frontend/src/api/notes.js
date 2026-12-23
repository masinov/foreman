import { segment } from "./client";

/** One note of a project, by its id or key, as it is now. */
export function getNote(client, projectId, note, options) {
  return client.get(`/projects/${segment(projectId)}/notes/${segment(note)}`, options);
}
