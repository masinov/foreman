import { matchRoute, ROUTES } from "./routes";
import { isAppPath, paths } from "./paths";

describe("route table", () => {
  it.each([
    ["/dashboard", "workspace", {}],
    ["/dashboard/settings", "workspace-settings", {}],
    ["/dashboard/roles-and-workflows", "definitions", {}],
    ["/dashboard/people", "people", {}],
    ["/dashboard/machines", "machines", {}],
    ["/dashboard/machines/resources", "machines-resources", {}],
    ["/dashboard/machines/resources/gpu", "machine-resource", { resourceName: "gpu" }],
    ["/dashboard/machines/workers/box", "worker", { workerName: "box" }],
    ["/dashboard/projects/p1/resources", "project-resources", { projectId: "p1" }],
    ["/dashboard/projects/p1/resources/gpu", "project-resource", { projectId: "p1", resourceName: "gpu" }],
    ["/dashboard/set-password/s3-cret", "set-password", { secret: "s3-cret" }],
    ["/dashboard/device", "device", {}],
    ["/dashboard/projects/p1", "project", { projectId: "p1" }],
    ["/dashboard/projects/p1/sprints", "project-sprints", { projectId: "p1" }],
    ["/dashboard/projects/p1/backlog", "project-backlog", { projectId: "p1" }],
    ["/dashboard/projects/p1/findings", "project-findings", { projectId: "p1" }],
    ["/dashboard/projects/p1/notes", "project-notes", { projectId: "p1" }],
    ["/dashboard/projects/p1/activity", "project-activity", { projectId: "p1" }],
    ["/dashboard/projects/p1/finished-sprints", "project-finished", { projectId: "p1" }],
    ["/dashboard/projects/p1/settings", "project-settings", { projectId: "p1" }],
    ["/dashboard/projects/p1/settings/workflow", "project-settings-workflow", { projectId: "p1" }],
    ["/dashboard/projects/p1/settings/people", "project-settings-people", { projectId: "p1" }],
    ["/dashboard/sprints/s1", "sprint", { sprintId: "s1" }],
    ["/dashboard/sprints/s1/board", "sprint-board", { sprintId: "s1" }],
    ["/dashboard/tasks/t1", "task", { taskId: "t1" }],
    ["/dashboard/tasks/t1/timeline", "task-timeline", { taskId: "t1" }],
    ["/dashboard/tasks/t1/changes", "task-changes", { taskId: "t1" }],
    ["/dashboard/tasks/t1/checks", "task-checks", { taskId: "t1" }],
    ["/dashboard/sprints/s1/checks", "sprint-checks", { sprintId: "s1" }],
    ["/dashboard/tasks/t1/activity", "task-activity", { taskId: "t1" }],
    ["/dashboard/FOR-246", "key", { key: "FOR-246" }],
    ["/dashboard/for-f62", "key", { key: "for-f62" }],
    ["/dashboard/FOR-N3/", "key", { key: "FOR-N3" }],
  ])("resolves %s", (pathname, name, params) => {
    const match = matchRoute(pathname);
    expect(match.route.name).toBe(name);
    expect(match.params).toEqual(params);
  });

  it("ignores a trailing slash and decodes ids", () => {
    expect(matchRoute("/dashboard/").route.name).toBe("workspace");
    expect(matchRoute("/dashboard/projects/a%20b/").params).toEqual({ projectId: "a b" });
  });

  it("resolves unknown paths to not-found", () => {
    for (const pathname of ["/dashboard/nope", "/dashboard/FOR-", "/dashboard/Sprint%2058", "/dashboard/FOR-1/x", "/dashboard/projects", "/dashboard/tasks/t1/extra/more", "/elsewhere"]) {
      expect(matchRoute(pathname).route.name).toBe("not-found");
    }
  });

  it("builds every address it resolves", () => {
    expect(matchRoute(paths.projectSettingsWorkflow("x/y")).params).toEqual({ projectId: "x/y" });
    expect(matchRoute(paths.taskChecks("t")).route.name).toBe("task-checks");
    expect(matchRoute(paths.sprintBoard("s")).route.name).toBe("sprint-board");
    expect(matchRoute(paths.setPassword("a/b")).params).toEqual({ secret: "a/b" });
    expect(paths.projectResource("p", { name: "gpu", worker_name: "box" })).toBe("/dashboard/machines/resources/gpu?worker=box&project=p");
    expect(paths.projectResources("p")).toBe("/dashboard/machines/resources?project=p");
    expect(paths.machinesResources({ project: "p", tab: "waits" })).toBe("/dashboard/machines/resources?project=p&tab=waits");
    expect(paths.machines("p")).toBe("/dashboard/machines?project=p");
    expect(paths.machines()).toBe("/dashboard/machines");
    expect(paths.machineResource({ name: "staging", worker_name: null })).toBe("/dashboard/machines/resources/staging");
    expect(paths.device()).toBe("/dashboard/device");
    expect(paths.key("FOR-246")).toBe("/dashboard/FOR-246");
    expect(paths.device("ABCD-EFGH")).toBe("/dashboard/device?code=ABCD-EFGH");
    expect(matchRoute(new URL(paths.device("AB CD"), "http://x").pathname).route.name).toBe("device");
  });

  it("marks the pages for someone who is not signed in, each with a page", async () => {
    const { SIGNED_OUT_PAGES } = await import("./pages");
    const signedOut = ROUTES.filter((route) => route.signedOut).map((route) => route.name);
    expect(signedOut).toEqual(["set-password"]);
    expect(Object.keys(SIGNED_OUT_PAGES)).toEqual(signedOut);
  });

  it("names the commands for a route without a page, from the manual", () => {
    const byName = Object.fromEntries(ROUTES.map((route) => [route.name, route]));
    expect(byName.task.cli({ taskId: "t1" })).toContain("foreman approve t1");
    expect(byName["sprint-board"].cli({ sprintId: "s1" })).toEqual(["foreman board"]);
    expect(byName["project-settings"].cli({ projectId: "p1" })).toEqual(["foreman config p1"]);
    for (const route of ROUTES) {
      for (const command of route.cli?.({ projectId: "p", sprintId: "s", taskId: "t", resourceName: "r", workerName: "w" }) ?? []) {
        expect(command).toMatch(/^foreman [a-z]/);
      }
    }
  });

  it("routes every path under /dashboard itself, and nothing else", () => {
    expect(isAppPath("/dashboard/tasks/t")).toBe(true);
    expect(isAppPath("/dashboard/legacy")).toBe(true);
    expect(isAppPath("/api/v1/projects")).toBe(false);
    expect(matchRoute("/dashboard/legacy").route.name).toBe("not-found");
    expect(matchRoute("/dashboard/legacy/projects/p").route.name).toBe("not-found");
  });
});

describe("pageKey", () => {
  it("is the same for the tabs of one thing and different for another thing or page", async () => {
    const { pageKey } = await import("./pages");
    const task = { taskId: "t-1" };
    expect(pageKey("task-activity", task)).toBe(pageKey("task", task));
    expect(pageKey("task-changes", task)).toBe(pageKey("task-checks", task));
    expect(pageKey("task", { taskId: "t-2" })).not.toBe(pageKey("task", task));
    expect(pageKey("project-activity", { projectId: "p" })).not.toBe(pageKey("project", { projectId: "p" }));
    expect(pageKey("sprint-board", { sprintId: "s" })).toBe(pageKey("sprint", { sprintId: "s" }));
    expect(pageKey("project-settings-roles", { projectId: "p" })).toBe(pageKey("project-settings", { projectId: "p" }));
    expect(pageKey("project-settings-people", { projectId: "p" })).toBe(pageKey("project-settings", { projectId: "p" }));
    // The backlog and the settings are pages of their own, not tabs of the project.
    expect(pageKey("project-backlog", { projectId: "p" })).not.toBe(pageKey("project", { projectId: "p" }));
    expect(pageKey("project-findings", { projectId: "p" })).toBe(pageKey("project-backlog", { projectId: "p" }));
    expect(pageKey("project-settings-notes", { projectId: "p" })).toBe(pageKey("project-settings", { projectId: "p" }));
    expect(pageKey("project-settings", { projectId: "p" })).not.toBe(pageKey("project", { projectId: "p" }));
  });
});
