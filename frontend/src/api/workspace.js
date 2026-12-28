/**
 * The workspace overview (GET /api/v1/workspace): every project with its
 * engine, active sprint, needs-you and backlog counts and when something last happened.
 * Needs you and the activity have their own modules.
 */

/** Whether a worker holds a project (ADR-0043): the program, not the work. */
export const ENGINE_STATES = {
  running: "running",
  notRunning: "not_running",
};

/**
 * Every project, the workspace's block when it is blocked, and `canHoldAll`:
 * whether the reader may pause, stop, resume, block and unblock every project
 * at once (an administrator's, ADR-0050).
 */
export function getWorkspace(client, options) {
  return client
    .get("/workspace", options)
    .then((payload) => ({
      projects: payload?.projects ?? [],
      block: payload?.block ?? null,
      canHoldAll: Boolean(payload?.can_hold_all),
    }));
}
