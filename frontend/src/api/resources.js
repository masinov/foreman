import { queryString, segment } from "./client";

/**
 * The registry of resources (ADR-0051 decision 9), read only: the server's and
 * the workers' are changed at the server's terminal (ADR-0017), and so is a
 * project's for now.
 */

/** Where a resource lives. */
export const PLACES = { project: "project", server: "server", worker: "worker" };

/** Who decides its use. */
export const DECIDERS = { nobody: "nobody", foreman: "foreman", manager: "manager" };

/**
 * Everything a project's steps may hold: its own, the server's it uses, the
 * server's caps on a backend's steps, and those of the workers that may serve
 * it. A hold or a wait of another project's says only that it is one.
 */
export function listProjectResources(client, projectId, options) {
  return client
    .get(`/projects/${segment(projectId)}/resources`, options)
    .then((payload) => ["resources", "uses", "caps", "of_workers"].flatMap((key) => payload?.[key] ?? []));
}

/**
 * The server's and the workers' resources, for an administrator. The projects'
 * own are in the same answer and left out: each is on its project's page.
 */
export function listSharedResources(client, options) {
  return client
    .get("/resources", options)
    .then((payload) => (payload?.resources ?? []).filter((resource) => resource.place !== PLACES.project));
}

/** One worker's resources, for an administrator. */
export function listWorkerResources(client, workerName, options) {
  return client.get(`/resources${queryString({ worker: workerName })}`, options).then((payload) => payload?.resources ?? []);
}
