import { paths } from "./paths";

// The bar's entries (docs/design/dashboard-v7/README.md, "Second round"): one
// level at a time, the workspace's pages or one project's, and none under
// another. An entry is `{ id, label, icon, href, count?, attention? }`.

const waits = (count) => (count > 0 ? { count, attention: true } : {});

/** The workspace's pages. The accounts and the machines are an administrator's (ADR-0050). */
export function workspacePlaces({ projects, session }) {
  const administrator = Boolean(session?.is_administrator);
  const waiting = (projects ?? []).reduce((sum, project) => sum + (project.needs_you ?? 0), 0);
  return [
    { id: "projects", label: "Projects", icon: "folder", href: paths.workspace(), ...waits(waiting) },
    administrator ? { id: "resources", label: "Resources", icon: "machines", href: paths.machines() } : null,
    { id: "definitions", label: "Roles and workflows", icon: "branch", href: paths.definitions() },
    administrator ? { id: "people", label: "People", icon: "people", href: paths.people() } : null,
    { id: "workspace-settings", label: "Settings", icon: "settings", href: paths.workspaceSettings() },
  ].filter(Boolean);
}

/** A project's pages. Sprints leads to the sprint under way, and to all of them while there is none. */
export function projectPlaces(project) {
  const { id, active_sprint: active } = project;
  return [
    { id: "overview", label: "Overview", icon: "resources", href: paths.project(id) },
    { id: "sprints", label: "Sprints", icon: "clock", href: active ? paths.sprint(active.id) : paths.projectSprints(id) },
    { id: "backlog", label: "Backlog", icon: "inbox", href: paths.projectBacklog(id), ...waits(project.backlog_needs_you ?? 0) },
    { id: "activity", label: "Activity", icon: "activity", href: paths.projectActivity(id) },
    { id: "settings", label: "Settings", icon: "settings", href: paths.projectSettings(id) },
  ];
}

/** The entry of each route: `[id, exact]`; without `exact` it is the nearest one to a page that has none. */
const ENTRY = {
  workspace: ["projects", true],
  "workspace-settings": ["workspace-settings", true],
  definitions: ["definitions", true],
  people: ["people", true],
  machines: ["resources", true],
  "machines-resources": ["resources", true],
  "machine-resource": ["resources", false],
  worker: ["resources", false],
  device: ["workspace-settings", false],
  project: ["overview", true],
  "project-sprints": ["sprints", true],
  "project-finished": ["sprints", true],
  "project-backlog": ["backlog", true],
  "project-findings": ["backlog", true],
  "project-notes": ["settings", false],
  "project-activity": ["activity", true],
  "project-resources": ["settings", false],
  "project-resource": ["settings", false],
  "project-settings": ["settings", true],
  "project-settings-workflow": ["settings", true],
  "project-settings-roles": ["settings", true],
  "project-settings-people": ["settings", true],
  "project-settings-notes": ["settings", true],
  // A key is on its way to its thing's page, and there is nothing at the other.
  key: null,
  "not-found": null,
};

/** Which entry is selected: `{ id, exact }`, or null. A sprint is under Sprints, a task where it is filed. */
export function placeOf(route, { task = null } = {}) {
  if (route.level === "sprint") return { id: "sprints", exact: true };
  if (route.level === "task") return task ? { id: task.in_backlog ? "backlog" : "sprints", exact: false } : null;
  const entry = ENTRY[route.name];
  return entry ? { id: entry[0], exact: entry[1] } : null;
}
