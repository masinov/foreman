import { screen, waitFor } from "@testing-library/react";

import { accessRoutes } from "../testing/accessFixture";
import { createFakeFetch, renderApp } from "../testing/fakeApi";
import { projectRoutes } from "../testing/projectFixture";
import { settingsRoutes } from "../testing/settingsFixture";
import { sprintRoutes } from "../testing/sprintFixture";
import { TASK_ID, taskRoutes } from "../testing/taskFixture";
import { ROUTES } from "./routes";

const PROJECT = "/dashboard/projects/foreman";
const SPRINT = "/dashboard/sprints/sprint-56";
const TASK = `/dashboard/tasks/${TASK_ID}`;
const SPRINT_TITLE = "Sprint 56: engine truthfulness";
const TASK_TITLE = "Make the test step report what happened";

/** What is inside a project and answers at an address of its own: the address, where it ends, and the title of the page there. */
const ADDRESSES = {
  // The project's page. Until 2026-12-29 its Overview was here and every sprint at /sprints.
  project: [PROJECT, PROJECT, "Sprints"],
  "project-sprints": [`${PROJECT}/sprints`, PROJECT, "Sprints"],
  "project-finished": [`${PROJECT}/finished-sprints`, `${PROJECT}/finished-sprints`, "Finished sprints"],
  "project-backlog": [`${PROJECT}/backlog`, `${PROJECT}/backlog`, "Backlog"],
  "project-findings": [`${PROJECT}/findings`, `${PROJECT}/findings`, "Backlog"],
  "project-activity": [`${PROJECT}/activity`, `${PROJECT}/activity`, "Activity"],
  "project-notes": [`${PROJECT}/notes`, `${PROJECT}/settings/notes`, "Settings"],
  "project-resources": [`${PROJECT}/resources`, "/dashboard/machines/resources?project=foreman", "Resources"],
  "project-resource": [`${PROJECT}/resources/staging`, "/dashboard/machines/resources/staging?project=foreman", null],
  "project-settings": [`${PROJECT}/settings`, `${PROJECT}/settings`, "Settings"],
  "project-settings-workflow": [`${PROJECT}/settings/workflow`, `${PROJECT}/settings/workflow`, "Settings"],
  "project-settings-roles": [`${PROJECT}/settings/roles`, `${PROJECT}/settings/roles`, "Settings"],
  "project-settings-people": [`${PROJECT}/settings/people`, `${PROJECT}/settings/people`, "Settings"],
  "project-settings-notes": [`${PROJECT}/settings/notes`, `${PROJECT}/settings/notes`, "Settings"],
  sprint: [SPRINT, SPRINT, SPRINT_TITLE],
  "sprint-board": [`${SPRINT}/board`, `${SPRINT}/board`, SPRINT_TITLE],
  "sprint-activity": [`${SPRINT}/activity`, `${SPRINT}/activity`, SPRINT_TITLE],
  "sprint-checks": [`${SPRINT}/checks`, `${SPRINT}/checks`, SPRINT_TITLE],
  task: [TASK, TASK, TASK_TITLE],
  "task-timeline": [`${TASK}/timeline`, `${TASK}/timeline`, TASK_TITLE],
  "task-changes": [`${TASK}/changes`, `${TASK}/changes`, TASK_TITLE],
  "task-checks": [`${TASK}/checks`, `${TASK}/checks`, TASK_TITLE],
  "task-activity": [`${TASK}/activity`, `${TASK}/activity`, TASK_TITLE],
};

// The workspace's own pages, which did not move.
const WORKSPACE = {
  workspace: ["/dashboard", "/dashboard", "Projects"],
  "workspace-settings": ["/dashboard/settings", "/dashboard/settings", "Settings"],
  definitions: ["/dashboard/roles-and-workflows", "/dashboard/roles-and-workflows", "Roles and workflows"],
  people: ["/dashboard/people", "/dashboard/people", "People"],
  machines: ["/dashboard/machines", "/dashboard/machines", "Resources"],
  "machines-resources": ["/dashboard/machines/resources", "/dashboard/machines/resources", "Resources"],
};

const at = () => `${window.location.pathname}${window.location.search}`;
const everything = () => ({ ...accessRoutes(), ...taskRoutes(), ...sprintRoutes(), ...projectRoutes(), ...settingsRoutes() });

describe("an address", () => {
  it("is here for every page of a project, a sprint and a task", () => {
    const inside = ROUTES.filter((route) => ["project", "sprint", "task"].includes(route.level)).map((route) => route.name);
    expect(Object.keys(ADDRESSES).sort()).toEqual(inside.sort());
  });

  it.each(Object.entries({ ...ADDRESSES, ...WORKSPACE }))("of %s leads to the page that has it", async (_name, [address, ends, title]) => {
    renderApp(address, createFakeFetch(everything()));
    await waitFor(() => expect(at()).toBe(ends));
    if (title) expect(await screen.findByRole("heading", { level: 1, name: title })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Nothing is at this address" })).toBeNull();
  });

  it("of a sprint's Details on a phone leads to its page, which has them", async () => {
    renderApp(`${SPRINT}?tab=details`, createFakeFetch(everything()));
    expect(await screen.findByRole("region", { name: "Sprint" })).toHaveTextContent("Spend");
    expect(await screen.findByRole("table", { name: "To do" })).toBeInTheDocument();
  });
});
