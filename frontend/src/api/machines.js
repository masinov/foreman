import { queryString, segment } from "./client";

/**
 * The machines that run steps, this server first: `[{ kind, name, working,
 * last_seen_at, steps }]`. With `projectId`, those that work for it.
 */
export function listMachines(client, { projectId = null, ...options } = {}) {
  return client
    .get(projectId ? `/projects/${segment(projectId)}/machines` : "/machines", options)
    .then((payload) => payload?.machines ?? []);
}

/** What the steps that ended since each of `moments` cost, in their order. */
export function getSpendSince(client, moments, options) {
  return client
    .get(`/spend${queryString({ since: moments })}`, options)
    .then((payload) => (payload?.spend ?? []).map((entry) => entry.cost_usd));
}

/**
 * A project's default branch: `{ branch, tests, ci }`. `tests` is null where
 * Foreman does not know whether it passes them; `ci` is what CI said of it
 * (`state`, `words`), and says itself when that is not read (`reads`, `why`).
 */
export function getDefaultBranch(client, projectId, options) {
  return client.get(`/projects/${segment(projectId)}/default-branch`, options);
}
