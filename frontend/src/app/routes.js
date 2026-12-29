import { FOUND, readKey } from "../api/find";
import { DASHBOARD, normalizePath } from "./paths";

/**
 * The route table (ADR-0020, decision 6). Each route names its level, which
 * drives the bar, and a title for the browser tab.
 *
 * `signedOut` marks a page for someone who is not signed in: it is drawn
 * outside the sign-in and the shell, and loads nothing of the workspace.
 *
 * `only` narrows a pattern that would take any word to the ones it is for.
 *
 * Which page each has is in pages.js.
 */
export const ROUTES = [
  {
    name: "workspace",
    pattern: "",
    level: "workspace",
    title: "Workspace",
  },
  {
    name: "workspace-settings",
    pattern: "/settings",
    level: "workspace",
    title: "Workspace settings",
  },
  {
    name: "definitions",
    pattern: "/roles-and-workflows",
    level: "workspace",
    title: "Roles and workflows",
  },
  {
    name: "people",
    pattern: "/people",
    level: "workspace",
    title: "People",
  },
  {
    name: "machines",
    pattern: "/machines",
    level: "workspace",
    title: "Resources",
  },
  {
    name: "machines-resources",
    pattern: "/machines/resources",
    level: "workspace",
    title: "Resources",
  },
  {
    name: "machine-resource",
    pattern: "/machines/resources/:resourceName",
    level: "workspace",
    title: "Resource",
  },
  {
    name: "worker",
    pattern: "/machines/workers/:workerName",
    level: "workspace",
    title: "Worker",
  },
  {
    name: "set-password",
    pattern: "/set-password/:secret",
    level: "workspace",
    title: "Set your password",
    signedOut: true,
  },
  {
    name: "device",
    pattern: "/device",
    level: "workspace",
    title: "Sign in the command line",
  },
  {
    name: "project",
    pattern: "/projects/:projectId",
    level: "project",
    title: "Project, Sprints",
  },
  {
    // Where the list of sprints was until the third round (2026-12-29): it leads to the project's page, which has it.
    name: "project-sprints",
    pattern: "/projects/:projectId/sprints",
    level: "project",
    title: "Project, Sprints",
  },
  {
    name: "project-backlog",
    pattern: "/projects/:projectId/backlog",
    level: "project",
    title: "Backlog",
  },
  {
    name: "project-findings",
    pattern: "/projects/:projectId/findings",
    level: "project",
    title: "Findings",
  },
  {
    // Where Notes was until the second round (2026-12-27): it leads to the settings' tab.
    name: "project-notes",
    pattern: "/projects/:projectId/notes",
    level: "project",
    title: "Project settings, Notes",
  },
  {
    name: "project-activity",
    pattern: "/projects/:projectId/activity",
    level: "project",
    title: "Project, Activity",
  },
  {
    // Where a project's Resources was until the second round: it leads to the workspace's, narrowed to it.
    name: "project-resources",
    pattern: "/projects/:projectId/resources",
    level: "project",
    title: "Resources",
  },
  {
    name: "project-resource",
    pattern: "/projects/:projectId/resources/:resourceName",
    level: "project",
    title: "Resource",
  },
  {
    name: "project-finished",
    pattern: "/projects/:projectId/finished-sprints",
    level: "project",
    title: "Project, Finished sprints",
  },
  {
    name: "project-settings",
    pattern: "/projects/:projectId/settings",
    level: "project",
    title: "Project settings, General",
  },
  {
    name: "project-settings-workflow",
    pattern: "/projects/:projectId/settings/workflow",
    level: "project",
    title: "Project settings, Workflow",
  },
  {
    name: "project-settings-roles",
    pattern: "/projects/:projectId/settings/roles",
    level: "project",
    title: "Project settings, Roles",
  },
  {
    name: "project-settings-people",
    pattern: "/projects/:projectId/settings/people",
    level: "project",
    title: "Project settings, People",
  },
  {
    name: "project-settings-notes",
    pattern: "/projects/:projectId/settings/notes",
    level: "project",
    title: "Project settings, Notes",
  },
  {
    name: "sprint",
    pattern: "/sprints/:sprintId",
    level: "sprint",
    title: "Sprint, list",
  },
  {
    name: "sprint-board",
    pattern: "/sprints/:sprintId/board",
    level: "sprint",
    title: "Sprint, board",
  },
  {
    name: "sprint-activity",
    pattern: "/sprints/:sprintId/activity",
    level: "sprint",
    title: "Sprint, Activity",
  },
  {
    name: "sprint-checks",
    pattern: "/sprints/:sprintId/checks",
    level: "sprint",
    title: "Sprint, Checks and releases",
  },
  {
    name: "task",
    pattern: "/tasks/:taskId",
    level: "task",
    title: "Task, Overview",
  },
  {
    name: "task-timeline",
    pattern: "/tasks/:taskId/timeline",
    level: "task",
    title: "Task, Timeline",
  },
  {
    name: "task-changes",
    pattern: "/tasks/:taskId/changes",
    level: "task",
    title: "Task, Changes",
  },
  {
    name: "task-checks",
    pattern: "/tasks/:taskId/checks",
    level: "task",
    title: "Task, Checks",
  },
  {
    name: "task-activity",
    pattern: "/tasks/:taskId/activity",
    level: "task",
    title: "Task, Activity",
  },
  {
    name: "key",
    pattern: "/:key",
    level: "workspace",
    title: "Find",
    only: ({ key }) => ![undefined, FOUND.sprint].includes(readKey(key)?.kind),
  },
];

export const NOT_FOUND = { name: "not-found", level: "workspace", title: "Not found" };

function compile(pattern) {
  const segments = `${DASHBOARD}${pattern}`.split("/").filter(Boolean);
  return (parts) => {
    if (parts.length !== segments.length) return null;
    const params = {};
    for (let index = 0; index < segments.length; index += 1) {
      const expected = segments[index];
      const actual = parts[index];
      if (expected.startsWith(":")) {
        try {
          params[expected.slice(1)] = decodeURIComponent(actual);
        } catch {
          return null;
        }
      } else if (expected !== actual) {
        return null;
      }
    }
    return params;
  };
}

const MATCHERS = ROUTES.map((route) => ({ route, match: compile(route.pattern) }));

/** Resolve a pathname to `{ route, params }`; unknown paths resolve to NOT_FOUND. */
export function matchRoute(pathname) {
  const parts = normalizePath(pathname).split("/").filter(Boolean);
  for (const { route, match } of MATCHERS) {
    const params = match(parts);
    if (params && (route.only?.(params) ?? true)) return { route, params };
  }
  return { route: NOT_FOUND, params: {} };
}
