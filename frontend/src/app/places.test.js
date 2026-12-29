import { placeOf, projectPlaces, workspacePlaces } from "./places";
import { matchRoute, NOT_FOUND, ROUTES } from "./routes";

const WORKSPACE = workspacePlaces({ projects: [{ needs_you: 2 }, { needs_you: 1 }], session: { is_administrator: true } });
const PROJECT = projectPlaces({ id: "p", active_sprint: { id: "s1" } });

// Every route of the table: the entry it selects and whether it is that entry's own page.
const SELECTED = {
  workspace: ["projects", true],
  "workspace-settings": ["workspace-settings", true],
  definitions: ["definitions", true],
  people: ["people", true],
  machines: ["resources", true],
  "machines-resources": ["resources", true],
  "machine-resource": ["resources", false],
  worker: ["resources", false],
  device: ["workspace-settings", false],
  project: ["sprints", true],
  "project-sprints": ["sprints", true],
  "project-finished": ["sprints", false],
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
  sprint: ["sprints", false],
  "sprint-board": ["sprints", false],
  "sprint-activity": ["sprints", false],
  "sprint-checks": ["sprints", false],
  task: ["sprints", false],
  "task-timeline": ["sprints", false],
  "task-changes": ["sprints", false],
  "task-checks": ["sprints", false],
  "task-activity": ["sprints", false],
  // Leads on at once.
  key: null,
};

describe("the selected entry", () => {
  const drawn = ROUTES.filter((route) => !route.signedOut);

  it("is said for every route of the table", () => {
    expect(drawn.map((route) => route.name).sort()).toEqual(Object.keys(SELECTED).sort());
  });

  it.each(drawn.map((route) => [route.name, route]))("%s has its own, in the bar of its level", (name, route) => {
    const place = placeOf(route, { task: { in_backlog: false } });
    expect(place && [place.id, place.exact]).toEqual(SELECTED[name]);
    if (!place) return;
    const bar = route.level === "workspace" ? WORKSPACE : PROJECT;
    expect(bar.filter((entry) => entry.id === place.id)).toHaveLength(1);
  });

  it("is Backlog for a task that waits there, and none until the task is known", () => {
    const task = ROUTES.find((route) => route.name === "task");
    expect(placeOf(task, { task: { in_backlog: true } })).toEqual({ id: "backlog", exact: false });
    expect(placeOf(task)).toBeNull();
    expect(placeOf(NOT_FOUND)).toBeNull();
  });
});

describe("an entry", () => {
  const selects = (entry) => placeOf(matchRoute(entry.href).route);

  it.each([
    ["the workspace", WORKSPACE],
    ["a project with a sprint under way", PROJECT],
    ["a project with none", projectPlaces({ id: "p", active_sprint: null })],
  ])("of %s leads to a page that selects it", (_name, entries) => {
    for (const entry of entries) expect(selects(entry)).toEqual({ id: entry.id, exact: true });
  });

  it("of a project are Sprints, Backlog, Activity and Settings, and Sprints is the project's page whatever runs", () => {
    for (const active_sprint of [{ id: "s1" }, null]) {
      const entries = projectPlaces({ id: "p", active_sprint });
      expect(entries.map((entry) => entry.label)).toEqual(["Sprints", "Backlog", "Activity", "Settings"]);
      expect(entries[0].href).toBe("/dashboard/projects/p");
    }
  });

  it("counts what needs the person", () => {
    expect(WORKSPACE[0]).toMatchObject({ count: 3, attention: true });
    expect(WORKSPACE[1].count).toBeUndefined();
  });
});
