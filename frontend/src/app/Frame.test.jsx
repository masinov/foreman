import { readFileSync } from "node:fs";
import { join } from "node:path";

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../testing/fakeApi";
import { accessRoutes } from "../testing/accessFixture";
import { stubWidth } from "../testing/phone";
import { ACTIVE, FINISHED, PLANNED, projectRoutes } from "../testing/projectFixture";
import { sprintPayload, sprintRoutes, taskPayload, TASKS, TASKS_URL } from "../testing/sprintFixture";
import { taskDetail, taskRoutes } from "../testing/taskFixture";
import { MEMBER_SESSION, workspacePayload } from "../testing/workspaceFixture";
import { OVERLAY_QUERY, OVERLAY_WITH_BAR_QUERY } from "./frame";
import { WORKSPACE_POLL_MS } from "./useLiveData";

const PROJECT = "/dashboard/projects/foreman";
const planned = { ...PLANNED, task_counts: { ...PLANNED.task_counts, todo: 6, total: 6 } };

/** Everything a page of the project asks for, and the task FOR-13 with its page. */
function routes({ task = taskDetail({ id: "t-run", task_key: "FOR-13", title: "Title of FOR-13" }) } = {}) {
  return {
    ...taskRoutes(),
    ...sprintRoutes(),
    ...accessRoutes(),
    ...projectRoutes({ queue: [ACTIVE, planned] }),
    "GET /api/v1/tasks/t-run": task,
  };
}

const bar = () => screen.getByRole("navigation", { name: "Foreman" });
const project = (name = "Foreman") => within(bar()).findByRole("list", { name });
const path = () => within(screen.getByRole("navigation", { name: "Where you are" })).getAllByRole("listitem").map((step) => step.textContent);
const menuButton = () => screen.getByRole("button", { name: "Open the menu" });
const drawer = () => screen.queryByRole("dialog", { name: "Menu" });

beforeEach(() => window.localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("the bar", () => {
  it("shows the workspace's places and the project's tree, as links", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const tree = await project();
    // Each is there once its own request has answered: the sprint's tasks (the
    // sprint's own link names FOR-13 too, before them), the count and the session.
    await within(tree).findByRole("link", { name: /^FOR-13/ });
    await within(tree).findByRole("link", { name: /^Finished sprints.*12$/ });
    await within(bar()).findByRole("link", { name: "People" });
    const links = (list) => within(list).getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")]);
    expect(links(screen.getByRole("list", { name: "Workspace" }))).toEqual([
      ["Projects, 2 need you", "/dashboard"],
      ["Machines and workers", "/dashboard/machines"],
      ["Roles and workflows", "/dashboard/roles-and-workflows"],
      ["People", "/dashboard/people"],
      ["Settings", "/dashboard/settings"],
    ]);
    expect(links(tree)).toEqual([
      ["Sprints", PROJECT],
      [`${ACTIVE.title}, Working on FOR-13 Develop`, "/dashboard/sprints/sprint-56"],
      ["FOR-14 Title of FOR-14, Waiting for merge approval", "/dashboard/tasks/t-merge"],
      ["FOR-13 Title of FOR-13, Waiting at Test", "/dashboard/tasks/t-run"],
      ["All 4 tasks", "/dashboard/sprints/sprint-56"],
      [planned.title, "/dashboard/sprints/sprint-57"],
      ["Finished sprints, 12", `${PROJECT}/finished-sprints`],
      ["Backlog", `${PROJECT}/backlog`],
      ["Activity", `${PROJECT}/activity`],
      ["Resources", `${PROJECT}/resources`],
      ["Settings", `${PROJECT}/settings`],
    ]);
    // A list as long as the finished sprints is a page, never nodes.
    expect(within(tree).queryByRole("link", { name: FINISHED[0].title })).toBeNull();
  });

  it("has an icon beside each place, and for a task, where there is no room for its status, a dot with the words unseen", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const tree = await project();
    const task = await within(tree).findByRole("link", { name: /^FOR-13/ });
    for (const name of ["Sprints", "Backlog", "Activity", "Resources", "Settings"]) {
      expect(within(tree).getByRole("link", { name }).querySelector("svg")).toHaveAttribute("aria-hidden", "true");
    }
    expect(task.querySelector("svg")).toBeNull();
    expect(task.querySelector(".status__dot")).toHaveAttribute("aria-hidden", "true");
    expect(within(task).getByText(/Waiting at Test/)).toHaveClass("visually-hidden");
  });

  it.each([
    ["/dashboard", "Projects", ["Workspace"]],
    ["/dashboard/roles-and-workflows", "Roles and workflows", ["Workspace", "Roles and workflows"]],
    ["/dashboard/machines", "Machines and workers", ["Workspace", "Machines and workers"]],
    ["/dashboard/machines/resources", "Machines and workers", ["Workspace", "Machines and workers"]],
    [`${PROJECT}/resources`, "Resources", ["Foreman", "Resources"]],
    ["/dashboard/people", "People", ["Workspace", "People"]],
    [`${PROJECT}`, "Sprints", ["Foreman"]],
    [`${PROJECT}/finished-sprints`, /^Finished sprints/, ["Foreman", "Finished sprints"]],
    [`${PROJECT}/findings`, "Backlog", ["Foreman", "Backlog"]],
    [`${PROJECT}/notes`, "Backlog", ["Foreman", "Backlog"]],
    [`${PROJECT}/activity`, "Activity", ["Foreman", "Activity"]],
    ["/dashboard/sprints/sprint-56/board", /^Sprint 56/, ["Foreman", "Sprint 56"]],
    ["/dashboard/tasks/t-run", /^FOR-13/, ["Foreman", "Sprint 56", "FOR-13"]],
  ])("marks the place of %s, and the path says it", async (address, name, steps) => {
    renderApp(address, createFakeFetch(routes()));
    const current = await within(bar()).findByRole("link", { current: "page" });
    expect(current).toHaveAccessibleName(typeof name === "string" ? new RegExp(`^${name}`) : name);
    await waitFor(() => expect(path()).toEqual(steps));
    expect(within(bar()).getAllByRole("link").filter((link) => link.hasAttribute("aria-current"))).toHaveLength(1);
  });

  it("marks the nearest place, not as the page, for a task that is not in it", async () => {
    const task = taskDetail({ id: "t-run", task_key: "FOR-90", status: "todo", in_backlog: true });
    renderApp("/dashboard/tasks/t-run", createFakeFetch(routes({ task })));
    expect(await within(bar()).findByRole("link", { current: true })).toHaveTextContent("Backlog");
    expect(within(bar()).queryByRole("link", { current: "page" })).toBeNull();
    await waitFor(() => expect(path()).toEqual(["Foreman", "Backlog", "FOR-90"]));
  });

  it.each([
    ["/dashboard/machines/workers/box", "Machines and workers", ["Workspace", "Machines and workers", "box"]],
    ["/dashboard/machines/resources/staging", "Machines and workers", ["Workspace", "Machines and workers", "staging"]],
    [`${PROJECT}/resources/staging`, "Resources", ["Foreman", "Resources", "staging"]],
  ])("marks the list that %s is of, and the path names it", async (address, name, steps) => {
    renderApp(address, createFakeFetch(routes()));
    await waitFor(() => expect(within(bar()).getByRole("link", { current: true })).toHaveTextContent(name));
    expect(within(bar()).queryByRole("link", { current: "page" })).toBeNull();
    await waitFor(() => expect(path()).toEqual(steps));
  });

  it("folds and opens a sprint from a button beside its link; planned ones start closed", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const tree = await project();
    const fold = await within(tree).findByRole("button", { name: `What is in ${planned.title}` });
    expect(fold).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(fold);
    expect(fold).toHaveAttribute("aria-expanded", "true");
    expect(within(tree).getByRole("link", { name: "All 6 tasks" })).toHaveAttribute("href", "/dashboard/sprints/sprint-57");
    expect(window.location.pathname).toBe(PROJECT);
    fireEvent.click(within(tree).getByRole("button", { name: "What is in Sprints" }));
    expect(within(tree).queryByRole("link", { name: /^Sprint 56/ })).toBeNull();
  });

  it("marks the sprint while the page's task is folded away in it", async () => {
    renderApp("/dashboard/tasks/t-run", createFakeFetch(routes()));
    const tree = await project();
    await within(tree).findByRole("link", { current: "page", name: /^FOR-13/ });
    fireEvent.click(within(tree).getByRole("button", { name: `What is in ${ACTIVE.title}` }));
    expect(within(tree).getByRole("link", { current: true })).toHaveTextContent(/^Sprint 56/);
  });

  it("has no People for someone who cannot open it", async () => {
    renderApp("/dashboard", createFakeFetch({ ...routes(), "GET /api/v1/session": MEMBER_SESSION }));
    await screen.findByRole("button", { name: /^You: Ana Example/ });
    expect(within(bar()).queryByRole("link", { name: "People" })).toBeNull();
  });

  it("keeps the project last looked at on the workspace's pages, and shows the first to a new browser", async () => {
    const { unmount } = renderApp("/dashboard", createFakeFetch(routes()));
    expect(await project("Foreman")).toBeInTheDocument();
    unmount();
    const visit = renderApp("/dashboard/projects/other", createFakeFetch(routes()));
    expect(await project("Other project")).toBeInTheDocument();
    visit.unmount();
    renderApp("/dashboard/settings", createFakeFetch(routes()));
    expect(await project("Other project")).toBeInTheDocument();
  });

  it("asks for a fixed number of things, however many nodes there are", async () => {
    const many = routes();
    many[TASKS_URL] = {
      tasks: Array.from({ length: 30 }, (_, index) =>
        taskPayload(`t${index}`, `FOR-${index}`, "in_progress", { step_running: true, workflow_current_step: "develop" }),
      ),
    };
    const fetchImpl = createFakeFetch(many);
    renderApp(`${PROJECT}/activity`, fetchImpl);
    const tree = await project();
    await within(tree).findByRole("link", { name: /^FOR-0/ });
    expect(within(tree).getAllByRole("link", { name: /^FOR-/ })).toHaveLength(8);
    await screen.findAllByRole("table", { name: /^Activity, / });
    expect(fetchImpl.calls.map((call) => call.url).sort()).toEqual([
      "/api/v1/projects/foreman/milestones?limit=25&offset=0",
      "/api/v1/projects/foreman/sprints?status=active&status=planned&order=queue",
      "/api/v1/projects/foreman/sprints?status=completed&limit=1&order=recent",
      "/api/v1/session",
      "/api/v1/sprints/sprint-56/tasks",
      // The page, the bar and the work ask for it: once together, and once for the menu that comes with the answer.
      ...Array(fetchImpl.calls.filter((call) => call.url === "/api/v1/workspace").length).fill("/api/v1/workspace"),
    ]);
    expect(fetchImpl.calls.filter((call) => call.url === "/api/v1/workspace").length).toBeLessThanOrEqual(2);
  });
});

describe("the work on a task's page", () => {
  it("comes with the frame's own answer when the task names its project before that", async () => {
    const all = routes();
    const answer = all["GET /api/v1/workspace"];
    const waiting = [];
    all["GET /api/v1/workspace"] = () => new Promise((resolve) => waiting.push(() => resolve(answer)));
    renderApp("/dashboard/tasks/t-run", createFakeFetch(all));
    await screen.findByRole("heading", { level: 1, name: "Title of FOR-13" });
    // Only the request the page opened with is answered: the line does not wait for one of its own.
    await act(async () => waiting[0]());
    expect(await within(screen.getByRole("banner")).findByRole("button", { name: /^Work: Working/ })).toBeInTheDocument();
  });
});

describe("the bar as work moves", () => {
  afterEach(() => vi.useRealTimers());

  it("follows the project's events, and gives the focus of a task that left to its sprint", async () => {
    const fetchImpl = createFakeFetch(routes());
    renderApp(`${PROJECT}/activity`, fetchImpl);
    const tree = await project();
    const task = await within(tree).findByRole("link", { name: /^FOR-13/ });
    act(() => task.focus());
    expect(task).toHaveFocus();
    const source = fetchImpl.EventSource.sources.find((entry) => entry.url === "/api/v1/projects/foreman/stream");

    vi.useFakeTimers();
    await act(() => vi.advanceTimersByTimeAsync(1600));
    fetchImpl.routes[TASKS_URL] = { tasks: TASKS.map((entry) => (entry.id === "t-run" ? { ...entry, status: "done" } : entry)) };
    act(() => source.emit({ type: "event", event: { id: "e1", event_type: "workflow.transition", task_id: "t-run" } }));
    await act(() => vi.advanceTimersByTimeAsync(3000));
    expect(within(tree).queryByRole("link", { name: /^FOR-13/ })).toBeNull();
    expect(within(tree).getByRole("link", { name: /^Sprint 56/ })).toHaveFocus();
  });

  it("does not take the focus when what left did not have it", async () => {
    const fetchImpl = createFakeFetch(routes());
    renderApp(`${PROJECT}/activity`, fetchImpl);
    await within(await project()).findByRole("link", { name: /^FOR-13/ });
    fetchImpl.routes[TASKS_URL] = { tasks: [] };
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await waitFor(() => expect(within(bar()).queryByRole("link", { name: /^FOR-13/ })).toBeNull());
    expect(document.body).toHaveFocus();
  });

  it("reads the tree again on a timer on a workspace page, which follows no project's events", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fetchImpl = createFakeFetch(routes());
    renderApp("/dashboard/settings", fetchImpl);
    await within(await project()).findByRole("link", { name: /^FOR-13/ });
    expect(fetchImpl.EventSource.sources).toHaveLength(0);
    fetchImpl.routes[TASKS_URL] = { tasks: [] };
    await act(() => vi.advanceTimersByTimeAsync(WORKSPACE_POLL_MS + 500));
    await waitFor(() => expect(within(bar()).queryByRole("link", { name: /^FOR-13/ })).toBeNull());
  });
});

describe("the bar at an address with nothing behind it", () => {
  it.each([
    ["project", "/dashboard/projects/foremanx", "There is no project foremanx"],
    ["sprint", "/dashboard/sprints/nope", "This sprint could not be shown"],
  ])("marks no place for an unknown %s, though it shows the project last looked at", async (_kind, address, says) => {
    window.localStorage.setItem("foreman.dashboard.project", "foreman");
    const missing = reply(404, { error: "Not found.", code: "not_found" });
    renderApp(address, createFakeFetch({ ...routes(), "GET /api/v1/sprints/nope": missing, "GET /api/v1/sprints/nope/tasks": missing }));
    expect(await screen.findByText(says)).toBeInTheDocument();
    const tree = await project();
    await within(tree).findByRole("link", { name: /^FOR-13/ });
    expect(within(bar()).queryAllByRole("link", { current: "page" })).toEqual([]);
    expect(within(bar()).queryAllByRole("link", { current: true })).toEqual([]);
  });
});

describe("the side bar where the window is narrow", () => {
  const side = () => document.querySelector(".manager-slot");
  const covers = () => side().classList.contains("manager-slot--over") && screen.queryByRole("dialog", { name: "Manager" }) !== null;

  it("covers the page up to the bar's own width more while the bar is shown", async () => {
    const resize = stubWidth(1213);
    window.localStorage.setItem("foreman.dashboard.manager.open", "true");
    renderApp(PROJECT, createFakeFetch(routes()));
    await project();
    expect(covers()).toBe(false);
    act(() => resize(1208));
    expect(covers()).toBe(true);
    // The bar put away gives its room to the page.
    fireEvent.click(screen.getByRole("button", { name: "Hide the bar" }));
    expect(covers()).toBe(false);
    act(() => resize(960));
    expect(covers()).toBe(true);
  });

  it("is given widths that tokens.css records", () => {
    const tokens = readFileSync(join(process.cwd(), "src", "styles", "tokens.css"), "utf8");
    const px = (name) => Number(new RegExp(`--${name}: (\\d+)px;`).exec(tokens)[1]);
    expect(OVERLAY_QUERY).toBe(`(max-width: ${px("breakpoint-manager-overlay")}px)`);
    expect(OVERLAY_WITH_BAR_QUERY).toBe(`(max-width: ${px("breakpoint-manager-overlay-with-bar")}px)`);
    expect(px("breakpoint-manager-overlay-with-bar")).toBe(px("breakpoint-manager-overlay") + px("bar-width"));
  });
});

describe("hiding the bar on a wide screen", () => {
  it("takes it away with no rail left, remembers it, and moves the focus each way", async () => {
    const { unmount } = renderApp(PROJECT, createFakeFetch(routes()));
    expect(screen.queryByRole("button", { name: "Show the bar" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Hide the bar" }));
    expect(document.querySelector(".bar")).toBeNull();
    expect(screen.getByRole("button", { name: "Show the bar" })).toHaveFocus();
    expect(screen.getByRole("navigation", { name: "Where you are" })).toBeInTheDocument();
    unmount();

    renderApp(PROJECT, createFakeFetch(routes()));
    expect(document.querySelector(".bar")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show the bar" }));
    expect(screen.getByRole("button", { name: "Hide the bar" })).toHaveFocus();
    expect(window.localStorage.getItem("foreman.dashboard.bar.hidden")).toBe("false");
  });
});

describe("the project switcher", () => {
  const open = async () => {
    const trigger = await screen.findByRole("button", { name: "Project: Foreman. Change project" });
    fireEvent.click(trigger);
    return { trigger, list: screen.getByRole("dialog", { name: "Change project" }) };
  };

  it("lists each project with what it does and what needs the person, and All projects", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const { trigger, list } = await open();
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(within(list).getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
      ["Foreman, Working on FOR-13 Develop, 2 need you", PROJECT],
      ["Other project, Not started", "/dashboard/projects/other"],
      ["All projects", "/dashboard"],
    ]);
    expect(within(list).getByRole("link", { current: true })).toHaveTextContent(/^Foreman/);
    expect(within(list).getByRole("searchbox", { name: "Find a project" })).toHaveFocus();
  });

  it("finds a project by name, and Enter opens it", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const { list } = await open();
    const field = within(list).getByRole("searchbox");
    fireEvent.change(field, { target: { value: "zz" } });
    expect(within(list).getByRole("status")).toHaveTextContent("No project matches “zz”.");
    fireEvent.keyDown(field, { key: "Enter" });
    expect(window.location.pathname).toBe(PROJECT);
    fireEvent.change(field, { target: { value: "OTHER" } });
    expect(within(within(list).getByRole("list", { name: "Projects" })).getAllByRole("link")).toHaveLength(1);
    fireEvent.keyDown(field, { key: "Enter" });
    expect(window.location.pathname).toBe("/dashboard/projects/other");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByRole("button", { name: "Project: Other project. Change project" })).toHaveFocus();
    expect(await project("Other project")).toBeInTheDocument();
  });

  it("moves with the arrow keys, and Escape or a click outside closes it", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const { trigger, list } = await open();
    fireEvent.keyDown(within(list).getByRole("searchbox"), { key: "ArrowDown" });
    expect(within(list).getByRole("link", { name: /^Foreman/ })).toHaveFocus();
    fireEvent.keyDown(document.activeElement, { key: "ArrowUp" });
    expect(within(list).getByRole("searchbox")).toHaveFocus();
    fireEvent.keyDown(document.activeElement, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(trigger).toHaveFocus();
    await open();
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("the bar on a phone", () => {
  const openDrawer = async (address = PROJECT, fetchImpl = createFakeFetch(routes())) => {
    const utils = renderApp(address, fetchImpl);
    await waitFor(() => expect(path()[0]).toBeTruthy());
    fireEvent.click(menuButton());
    await project();
    return utils;
  };
  let resize;
  beforeEach(() => {
    resize = stubWidth(390);
  });

  it("is a drawer opened from the strip, which keeps the wordmark and the path", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    expect(document.querySelector(".bar")).toBeNull();
    const strip = within(screen.getByRole("banner"));
    expect(strip.getByRole("link", { name: "Foreman" })).toHaveAttribute("href", "/dashboard");
    await waitFor(() => expect(path()).toEqual(["Foreman"]));
    fireEvent.click(menuButton());
    expect(drawer()).toHaveAttribute("aria-modal", "true");
    expect(screen.getByRole("button", { name: "Close the menu" })).toHaveFocus();
    expect(document.body.style.overflow).toBe("hidden");
    // Tab stays inside.
    screen.getByRole("button", { name: /^You/ }).focus();
    fireEvent.keyDown(document.activeElement, { key: "Tab" });
    expect(within(drawer()).getByRole("link", { name: "Foreman" })).toHaveFocus();
  });

  it.each([
    ["its ×", () => fireEvent.click(screen.getByRole("button", { name: "Close the menu" }))],
    ["a tap outside", () => fireEvent.click(document.querySelector(".drawer-backdrop"))],
    ["Escape", () => fireEvent.keyDown(document.activeElement, { key: "Escape" })],
  ])("closes on %s, and gives the focus back to the menu button", async (_name, close) => {
    await openDrawer();
    close();
    expect(drawer()).toBeNull();
    expect(menuButton()).toHaveFocus();
    expect(document.body.style.overflow).toBe("");
  });

  it("closes on a choice, and the focus goes to the page", async () => {
    await openDrawer();
    fireEvent.click(within(drawer()).getByRole("link", { name: "Activity" }));
    expect(window.location.pathname).toBe(`${PROJECT}/activity`);
    expect(drawer()).toBeNull();
    expect(screen.getByRole("main")).toHaveFocus();
    // Also when the choice is the page one is on.
    fireEvent.click(menuButton());
    fireEvent.click(within(drawer()).getByRole("link", { name: "Activity" }));
    expect(drawer()).toBeNull();
  });

  it("stays while a node is folded, and Escape closes the switcher before it", async () => {
    await openDrawer();
    fireEvent.click(within(drawer()).getByRole("button", { name: "What is in Sprints" }));
    fireEvent.click(within(drawer()).getByRole("button", { name: /^Project: / }));
    fireEvent.keyDown(screen.getByRole("searchbox", { name: "Find a project" }), { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Change project" })).toBeNull();
    expect(drawer()).toBeInTheDocument();
    fireEvent.keyDown(document.activeElement, { key: "Escape" });
    expect(drawer()).toBeNull();
  });

  it("is never open together with the side bar's sheet", async () => {
    window.localStorage.setItem("foreman.dashboard.manager.open", "true");
    renderApp(PROJECT, createFakeFetch(routes()));
    expect(document.querySelector(".manager-slot")).not.toBeNull();
    fireEvent.click(menuButton());
    expect(drawer()).toBeInTheDocument();
    expect(document.querySelector(".manager-slot")).toBeNull();
    fireEvent.click(within(screen.getByRole("banner")).getByRole("button", { name: "Manager" }));
    expect(drawer()).toBeNull();
    expect(document.querySelector(".manager-slot")).not.toBeNull();
  });

  it("does not come back open after the window was wide, and leaves the wide choice alone", async () => {
    await openDrawer();
    act(() => resize(1200));
    expect(drawer()).toBeNull();
    expect(document.querySelector(".bar")).not.toBeNull();
    act(() => resize(390));
    expect(document.querySelector(".bar")).toBeNull();
    expect(window.localStorage.getItem("foreman.dashboard.bar.hidden")).toBeNull();
  });

  it("says the work's line on a tap of its dot, for who may do nothing about it too", async () => {
    const payload = workspacePayload();
    renderApp("/dashboard/settings", createFakeFetch({ ...routes(), "GET /api/v1/workspace": { ...payload, can_hold_all: false } }));
    const work = await screen.findByRole("button", { name: /^Work: / });
    fireEvent.click(work);
    expect(within(screen.getByRole("menu", { name: "Work" })).getByText("Working on 1 task in 1 project")).toBeInTheDocument();
    work.focus();
    fireEvent.keyDown(work, { key: "Escape" });
    expect(screen.queryByRole("menu", { name: "Work" })).toBeNull();
  });
});

describe("the work in the strip", () => {
  it("is the workspace's on its pages, with what an administrator may do to all of it", async () => {
    const all = routes();
    all["POST /api/v1/workspace/pause"] = { task_keys: ["FOR-13", "FOR-14"] };
    all["POST /api/v1/workspace/stop"] = { task_keys: ["FOR-13"] };
    const fetchImpl = createFakeFetch(all);
    renderApp("/dashboard/settings", fetchImpl);
    const work = await screen.findByRole("button", { name: "Work: Working on 1 task in 1 project. Pause all, Stop all" });
    fireEvent.click(work);
    fireEvent.click(screen.getByRole("menuitem", { name: "Pause all" }));
    expect(await screen.findByText("Paused FOR-13 and FOR-14.")).toBeInTheDocument();

    // Stop all asks first.
    fireEvent.click(await screen.findByRole("button", { name: /^Work: / }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Stop all" }));
    const dialog = screen.getByRole("dialog", { name: "Stop every running step" });
    expect(fetchImpl.calls.some((call) => call.url === "/api/v1/workspace/stop")).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Stop all" }));
    expect(await screen.findByText("Stopped FOR-13.")).toBeInTheDocument();
  });

  it("shows a refusal where the action was", async () => {
    const all = routes();
    all["POST /api/v1/workspace/pause"] = reply(403, { error: "Only an administrator can do this.", code: "forbidden" });
    renderApp("/dashboard/settings", createFakeFetch(all));
    fireEvent.click(await screen.findByRole("button", { name: /^Work: / }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Pause all" }));
    expect(await within(screen.getByRole("banner")).findByRole("alert")).toHaveTextContent("Only an administrator can do this.");
  });

  it("is the project's on every page of a project", async () => {
    for (const address of [PROJECT, `${PROJECT}/activity`, "/dashboard/sprints/sprint-56", "/dashboard/tasks/t-run"]) {
      const { unmount } = renderApp(address, createFakeFetch(routes()));
      expect(
        await within(screen.getByRole("banner")).findByRole("button", { name: /^Work: Working on FOR-13 Develop\./ }),
      ).toBeInTheDocument();
      unmount();
    }
  });
});

describe("the path", () => {
  it("cuts a sprint's title, and a step in the middle, before the project's name and the task's key", async () => {
    const css = readFileSync(join(process.cwd(), "src", "styles", "shell.css"), "utf8");
    const rule = /\.path__step:not\(:first-child, :last-child\),\s*\.path__step--title\s*\{([^}]*)\}/.exec(css);
    expect(Number(/flex-shrink: (\d+);/.exec(rule[1])[1])).toBeGreaterThanOrEqual(100000);
    const titles = () => [...document.querySelectorAll(".path__step")].map((step) => step.classList.contains("path__step--title"));
    const { unmount } = renderApp("/dashboard/tasks/t-run", createFakeFetch(routes()));
    await waitFor(() => expect(titles()).toEqual([false, true, false]));
    unmount();
    renderApp("/dashboard/sprints/sprint-56", createFakeFetch(routes()));
    await waitFor(() => expect(titles()).toEqual([false, true]));
  });

  it("shows a title without a number whole, and links every step but the last", async () => {
    const all = routes();
    all["GET /api/v1/sprints/sprint-56"] = sprintPayload({ title: "Reliability: what is open" });
    renderApp("/dashboard/tasks/t-run", createFakeFetch(all));
    await waitFor(() => expect(path()).toEqual(["Foreman", "Reliability: what is open", "FOR-13"]));
    const nav = within(screen.getByRole("navigation", { name: "Where you are" }));
    expect(nav.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([PROJECT, "/dashboard/sprints/sprint-56"]);
    expect(nav.getByText("FOR-13")).toHaveAttribute("aria-current", "page");
  });
});
