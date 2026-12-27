import { useRememberedFlag } from "./remembered";

// Whether a side bar is open is remembered per browser, so it stays as it was
// across pages and reloads. The manager's (project and sprint pages) and the
// agent's (task pages) are remembered apart, and both are closed until the
// user opens them (owner, 2026-11-24).
const STORAGE_KEY = "foreman.dashboard.manager.open";
export const AGENT_STORAGE_KEY = "foreman.dashboard.agent.open";

/** The manager's side bar: `[open, setOpen]`, remembered in this browser. */
export function useManagerOpen() {
  return useRememberedFlag(STORAGE_KEY);
}

/** The agent's side bar on a task page: `[open, setOpen]`, remembered in this browser. */
export function useAgentOpen() {
  return useRememberedFlag(AGENT_STORAGE_KEY);
}

const PROJECT_PAGES = {
  project: "Overview",
  "project-sprints": "Sprints",
  "project-backlog": "Backlog",
  "project-findings": "Findings",
  "project-notes": "Notes",
  "project-activity": "Activity",
  "project-resources": "Resources",
  "project-resource": "Resources",
  "project-finished": "Finished sprints",
  "project-settings": "Settings",
  "project-settings-workflow": "Workflow settings",
  "project-settings-roles": "Role settings",
};

/**
 * The page the person is on, for "You are on: ...": a project's page or a
 * sprint's title. Null until a sprint has loaded, and for pages the manager
 * is not on (the workspace's; a task's, where the side bar is its agents').
 */
export function youAreOn(route, { sprint = null } = {}) {
  if (route.level === "project") return PROJECT_PAGES[route.name] || null;
  if (route.level === "sprint") return sprint?.title || null;
  return null;
}

/**
 * What the side bar needs of where the page is (`navigation`, useNavigation):
 * the project and, for the manager, the "You are on" label and the context
 * sent with a message. On a task page the side bar is the task's agents'.
 * `hasManager` (a side bar at all) is false on workspace pages.
 */
export function managerTarget(route, params, { ownProjectId, sprint }) {
  const page = youAreOn(route, { sprint });
  const context = { page: page || undefined };
  if (route.level === "sprint") context.sprint_id = params.sprintId;
  return { hasManager: route.level !== "workspace", projectId: ownProjectId, page, context };
}
