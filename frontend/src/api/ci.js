import { segment } from "./client";

/**
 * Put the failures of CI on a project's default branch aside, up to `commit`,
 * the last one the person saw: one that came after it still waits.
 */
export function putCiAside(client, projectId, { commit, reason = null }) {
  return client.post(`/projects/${segment(projectId)}/ci/aside`, { commit, reason });
}
