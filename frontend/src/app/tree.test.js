import { ACTIVE, FINISHED, PLANNED, sprint } from "../testing/projectFixture";
import { taskPayload } from "../testing/sprintFixture";
import { MEMBER_SESSION, SESSION, workspacePayload } from "../testing/workspaceFixture";
import { matchRoute } from "./routes";
import { nearest, projectNodes, trailOf, visibleIds, workspaceNodes } from "./tree";

const [FOREMAN] = workspacePayload().projects;
const running = (id, fields = {}) =>
  taskPayload(id, id.toUpperCase(), "in_progress", { workflow_current_step: "develop", step_running: true, ...fields });

function tree({ project = FOREMAN, queue = [ACTIVE, PLANNED], tasks = [], finished = 12 } = {}) {
  return projectNodes(project, { queue, tasks: { [ACTIVE.id]: tasks }, finished });
}

const sprintsOf = (nodes) => nodes[0].children;

describe("the workspace's nodes", () => {
  it("are the pages there are, with what needs the person across projects", () => {
    const nodes = workspaceNodes({ projects: [{ needs_you: 2 }, { needs_you: 1 }, {}], session: SESSION });
    expect(nodes.map((node) => node.label)).toEqual(["Projects", "Machines and workers", "Roles and workflows", "People", "Settings"]);
    expect(nodes[0]).toMatchObject({ count: 3, attention: true });
  });

  it("leave out People and the machines for someone who cannot open it, and while who they are is not known", () => {
    for (const session of [MEMBER_SESSION, null]) {
      expect(workspaceNodes({ projects: [], session }).map((node) => node.label)).toEqual([
        "Projects",
        "Roles and workflows",
        "Settings",
      ]);
    }
  });
});

describe("the project's nodes", () => {
  it("list the tasks under way or needing the person, and lead to the rest", () => {
    const nodes = tree({
      tasks: [
        taskPayload("done", "FOR-1", "done"),
        running("a"),
        taskPayload("queued", "FOR-3", "todo"),
        running("waiting", { step_running: false }),
        running("held", { step_running: false, hold: { kind: "pause", by: "ana", at: null } }),
        taskPayload("stuck", "FOR-6", "blocked"),
      ],
    });
    const active = sprintsOf(nodes)[0];
    expect(active.children.map((node) => [node.id, node.tone ?? null])).toEqual([
      ["task:stuck", "attention"],
      ["task:a", "running"],
      ["task:waiting", "idle"],
      ["task:held", "idle"],
      ["all:sprint-56", null],
    ]);
    expect(active.children.at(-1)).toMatchObject({ label: "All 4 tasks", href: "/dashboard/sprints/sprint-56" });
  });

  it("stop at eight tasks and five planned sprints", () => {
    const planned = Array.from({ length: 7 }, (_, index) => sprint(`p${index}`, `Planned ${index}`, "planned"));
    const nodes = tree({ queue: [ACTIVE, ...planned], tasks: Array.from({ length: 11 }, (_, index) => running(`t${index}`)) });
    expect(sprintsOf(nodes)[0].children).toHaveLength(9);
    expect(sprintsOf(nodes).map((node) => node.label)).toEqual([
      ACTIVE.title,
      ...planned.slice(0, 5).map((entry) => entry.title),
      "Finished sprints",
    ]);
  });

  it("start with planned sprints closed, and never name a finished one", () => {
    const planned = sprint("p", "Planned", "planned", { task_counts: { total: 6 } });
    const nodes = tree({ queue: [ACTIVE, planned, ...FINISHED] });
    const visible = visibleIds(nodes, {});
    expect(visible.has("sprint:p")).toBe(true);
    expect(visible.has("all:p")).toBe(false);
    expect(visibleIds(nodes, { "sprint:p": true }).has("all:p")).toBe(true);
    expect([...visible].some((id) => id === `sprint:${FINISHED[0].id}`)).toBe(false);
    expect(sprintsOf(nodes).at(-1)).toMatchObject({ label: "Finished sprints", count: 12 });
  });

  it("count on Backlog only what needs the person", () => {
    const backlog = (project) => tree({ project }).find((node) => node.id === "backlog");
    expect(backlog({ ...FOREMAN, backlog: 9, backlog_needs_you: 2 })).toMatchObject({ count: 2, attention: true });
    expect(backlog({ ...FOREMAN, backlog: 9, backlog_needs_you: 0 }).count).toBeNull();
  });
});

describe("the place of a page", () => {
  const queue = [ACTIVE, PLANNED];
  const visible = visibleIds(tree({ queue, tasks: [running("a")] }), {});
  const at = (path, loaded) => {
    const { route, params } = matchRoute(path);
    return nearest(trailOf(route, params, { queue, ...loaded }), visible);
  };
  const task = (id, fields) => ({ id, sprint_id: "sprint-56", in_backlog: false, ...fields });

  it.each([
    ["/dashboard/projects/foreman", "sprints"],
    ["/dashboard/projects/foreman/finished-sprints", "finished"],
    ["/dashboard/projects/foreman/backlog", "backlog"],
    ["/dashboard/projects/foreman/findings", "backlog"],
    ["/dashboard/projects/foreman/notes", "backlog"],
    ["/dashboard/projects/foreman/activity", "activity"],
    ["/dashboard/projects/foreman/resources", "resources"],
    ["/dashboard/projects/foreman/settings/people", "project-settings"],
    ["/dashboard/sprints/sprint-56/board", "sprint:sprint-56"],
    ["/dashboard/sprints/sprint-57", "sprint:sprint-57"],
  ])("of %s is its own node", (path, id) => {
    expect(at(path)).toEqual({ id, exact: true });
  });

  it("of a page that is not in the bar is the nearest one that is", () => {
    expect(at("/dashboard/tasks/a", { task: task("a") })).toEqual({ id: "task:a", exact: true });
    expect(at("/dashboard/tasks/q", { task: task("q") })).toEqual({ id: "sprint:sprint-56", exact: false });
    expect(at("/dashboard/tasks/b", { task: task("b", { in_backlog: true }) })).toEqual({ id: "backlog", exact: false });
    const finished = { sprint: FINISHED[0] };
    expect(at(`/dashboard/sprints/${FINISHED[0].id}`, finished)).toEqual({ id: "finished", exact: false });
    expect(at("/dashboard/tasks/old", { ...finished, task: task("old", { sprint_id: FINISHED[0].id }) })).toEqual({
      id: "finished",
      exact: false,
    });
    // A planned sprint past the five listed is still one of the sprints.
    const beyond = sprint("p9", "Planned 9", "planned");
    expect(at("/dashboard/sprints/p9", { sprint: beyond, queue: [...queue, beyond] })).toEqual({ id: "sprints", exact: false });
  });

  it("is no node while a task has not loaded, or for an address with no page or no such sprint", () => {
    expect(at("/dashboard/sprints/nope")).toEqual({ id: null, exact: false });
    expect(at("/dashboard/tasks/a")).toEqual({ id: null, exact: false });
    expect(at("/dashboard/nope")).toEqual({ id: null, exact: false });
  });
});
