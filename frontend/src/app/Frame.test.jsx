import { readFileSync } from "node:fs";
import { join } from "node:path";

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../testing/fakeApi";
import { accessRoutes } from "../testing/accessFixture";
import { stubWidth } from "../testing/phone";
import { ACTIVE, PLANNED, projectRoutes } from "../testing/projectFixture";
import { sprintPayload, sprintRoutes } from "../testing/sprintFixture";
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

const frame = () => within(screen.getByRole("banner"));
const bar = (name = "Foreman") => screen.getByRole("navigation", { name });
const inBar = (name = "Foreman") => screen.findByRole("navigation", { name });
const entries = (nav) => within(nav).getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")]);
const where = () => screen.queryByRole("navigation", { name: "Where you are" });
const menuButton = () => screen.getByRole("button", { name: "Open the menu" });
const drawer = () => screen.queryByRole("dialog", { name: "Menu" });

const WORKSPACE_ENTRIES = [
  ["Projects, 2 need you", "/dashboard"],
  ["Resources", "/dashboard/machines"],
  ["Roles and workflows", "/dashboard/roles-and-workflows"],
  ["People", "/dashboard/people"],
  ["Settings", "/dashboard/settings"],
];
const PROJECT_ENTRIES = [
  ["All projects", "/dashboard"],
  ["Sprints", PROJECT],
  ["Backlog", `${PROJECT}/backlog`],
  ["Activity", `${PROJECT}/activity`],
  ["Settings", `${PROJECT}/settings`],
];

beforeEach(() => window.localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("the bar", () => {
  it("has the workspace's pages on a workspace page, and nothing of a project", async () => {
    // Nor of the one last looked at.
    const { unmount } = renderApp(PROJECT, createFakeFetch(routes()));
    await inBar();
    unmount();
    renderApp("/dashboard/settings", createFakeFetch(routes()));
    await within(bar("Workspace")).findByRole("link", { name: "People" });
    await waitFor(() => expect(entries(bar("Workspace"))).toEqual(WORKSPACE_ENTRIES));
    expect(screen.queryByRole("button", { name: /^Project: / })).toBeNull();
    expect(bar("Workspace").querySelectorAll("ul")).toHaveLength(1);
  });

  it("has All projects, the switcher and the project's pages in a project, and no entry under another", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const nav = await inBar();
    expect(entries(nav)).toEqual(PROJECT_ENTRIES);
    expect(within(nav).getAllByRole("button").map((button) => button.getAttribute("aria-label"))).toEqual(["Project: Foreman. Change project"]);
    expect(nav.querySelectorAll("ul")).toHaveLength(1);
    expect(nav.querySelectorAll("li a svg[aria-hidden='true']")).toHaveLength(4);
  });

  it.each([
    ["the project's page", PROJECT, "page"],
    ["Finished sprints", `${PROJECT}/finished-sprints`, "true"],
    ["a sprint", "/dashboard/sprints/sprint-56", "true"],
    ["a sprint's board", "/dashboard/sprints/sprint-56/board", "true"],
    ["a task of a sprint", "/dashboard/tasks/t-run", "true"],
  ])("selects Sprints on %s, and leads to the project's page from there", async (_name, address, current) => {
    renderApp(address, createFakeFetch(routes()));
    const nav = await inBar();
    const selected = await within(nav).findByRole("link", { current: current === "page" ? "page" : true });
    expect(selected).toHaveTextContent("Sprints");
    expect(selected).toHaveAttribute("href", PROJECT);
    expect(nav.querySelectorAll("[aria-current]")).toHaveLength(1);
    fireEvent.click(selected);
    expect(window.location.pathname).toBe(PROJECT);
    expect(await screen.findByRole("heading", { level: 1, name: "Sprints" })).toBeInTheDocument();
  });

  it("names no page Overview, in a project or in the workspace", async () => {
    for (const address of [PROJECT, `${PROJECT}/finished-sprints`, "/dashboard/sprints/sprint-56", "/dashboard"]) {
      const { unmount } = renderApp(address, createFakeFetch(routes()));
      await screen.findByRole("heading", { level: 1 });
      await inBar(address === "/dashboard" ? "Workspace" : "Foreman");
      expect(document.body.textContent).not.toMatch(/overview/i);
      expect(document.title).not.toMatch(/overview/i);
      unmount();
    }
  });

  it("changes level with the page, and gives a focus it had to the entry of the new one", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const back = within(await inBar()).getByRole("link", { name: "All projects" });
    act(() => back.focus());
    fireEvent.click(back);
    await inBar("Workspace");
    expect(window.location.pathname).toBe("/dashboard");
    expect(within(bar("Workspace")).getByRole("link", { name: /^Projects/ })).toHaveFocus();
  });

  it("has no People and no Resources for someone who cannot open them", async () => {
    renderApp("/dashboard", createFakeFetch({ ...routes(), "GET /api/v1/session": MEMBER_SESSION }));
    await screen.findByRole("button", { name: /^You: Ana Example/ });
    expect(within(bar("Workspace")).queryByRole("link", { name: "People" })).toBeNull();
    expect(within(bar("Workspace")).queryByRole("link", { name: "Resources" })).toBeNull();
  });

  it("asks for the workspace and the session alone, beside what the page reads", async () => {
    const fetchImpl = createFakeFetch(routes());
    renderApp(`${PROJECT}/activity`, fetchImpl);
    await inBar();
    await screen.findAllByRole("table", { name: /^Activity, / });
    expect([...new Set(fetchImpl.calls.map((call) => call.url))].sort()).toEqual([
      "/api/v1/projects/foreman/activity/who",
      "/api/v1/projects/foreman/activity?limit=25&offset=0",
      "/api/v1/session",
      "/api/v1/workspace",
    ]);
    expect(fetchImpl.calls.filter((call) => call.url === "/api/v1/workspace").length).toBeLessThanOrEqual(2);
  });

  it("reads its figures again on a timer on a page that follows no project's events", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const fetchImpl = createFakeFetch(routes());
      renderApp("/dashboard/settings", fetchImpl);
      await within(await inBar("Workspace")).findByRole("link", { name: /^Projects.*2 need you/ });
      expect(fetchImpl.EventSource.sources).toHaveLength(0);
      const payload = workspacePayload();
      fetchImpl.routes["GET /api/v1/workspace"] = { ...payload, projects: payload.projects.map((entry) => ({ ...entry, needs_you: 0 })) };
      await act(() => vi.advanceTimersByTimeAsync(WORKSPACE_POLL_MS + 500));
      expect(await within(bar("Workspace")).findByRole("link", { name: "Projects" })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    ["project", "/dashboard/projects/foremanx", "There is no project foremanx"],
    ["sprint", "/dashboard/sprints/nope", "This sprint could not be shown"],
  ])("is the workspace's, with no entry selected, for an unknown %s", async (_kind, address, says) => {
    const missing = reply(404, { error: "Not found.", code: "not_found" });
    renderApp(address, createFakeFetch({ ...routes(), "GET /api/v1/sprints/nope": missing, "GET /api/v1/sprints/nope/tasks": missing }));
    expect(await screen.findByText(says)).toBeInTheDocument();
    const nav = await inBar("Workspace");
    expect(nav.querySelectorAll("[aria-current]")).toHaveLength(0);
  });
});

describe("the top bar", () => {
  it("has the page's title, state and actions, once, and no path on a page of the bar", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const title = await screen.findByRole("heading", { level: 1 });
    expect(title).toHaveTextContent("Sprints");
    expect(screen.getByRole("banner")).toContainElement(title);
    expect(await frame().findByRole("button", { name: "Pause" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Pause" })).toHaveLength(1);
    expect(frame().getByRole("button", { name: "Working" })).toHaveAttribute("title", "FOR-13 Develop");
    expect(where()).toBeNull();
  });

  it.each([
    ["/dashboard/sprints/sprint-56/board", "Back to Sprints", PROJECT, null],
    [`${PROJECT}/finished-sprints`, "Sprints", PROJECT, null],
    ["/dashboard/tasks/t-run", ACTIVE.title, "/dashboard/sprints/sprint-56", "FOR-13"],
    ["/dashboard/machines/workers/box", "Resources", "/dashboard/machines", null],
    ["/dashboard/machines/resources/staging", "Resources", "/dashboard/machines/resources", null],
    ["/dashboard/machines/resources/staging?project=foreman", "Resources", "/dashboard/machines/resources?project=foreman", null],
    [`${PROJECT}/resources/staging`, "Resources", "/dashboard/machines/resources?project=foreman", null],
  ])("has the way to the page that %s is inside", async (address, label, href, here) => {
    renderApp(address, createFakeFetch(routes()));
    await waitFor(() => expect(where()).not.toBeNull());
    const links = within(where()).getAllByRole("link");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveTextContent(label);
    expect(links[0]).toHaveAttribute("href", href);
    if (here) expect(within(where()).getByText(here)).toHaveAttribute("aria-current", "page");
  });

  it("leads a task of the backlog to the backlog", async () => {
    const task = taskDetail({ id: "t-run", task_key: "FOR-90", status: "todo", in_backlog: true });
    renderApp("/dashboard/tasks/t-run", createFakeFetch(routes({ task })));
    await waitFor(() => expect(where()).toHaveTextContent("Backlog/FOR-90"));
    expect(within(await inBar()).getByRole("link", { current: true })).toHaveTextContent("Backlog");
  });

  it("shows a sprint's title without a number whole", async () => {
    const all = routes();
    all["GET /api/v1/sprints/sprint-56"] = sprintPayload({ title: "Reliability: what is open" });
    renderApp("/dashboard/tasks/t-run", createFakeFetch(all));
    await waitFor(() => expect(where()).toHaveTextContent("Reliability: what is open/FOR-13"));
  });

  it("says what an action could not do over the page", async () => {
    const all = routes();
    all["POST /api/v1/sprints/sprint-56/pause"] = reply(403, { error: "Only an owner can do this.", code: "forbidden" });
    renderApp(PROJECT, createFakeFetch(all));
    fireEvent.click(await frame().findByRole("button", { name: "Pause" }));
    expect(await within(screen.getByRole("main")).findByRole("alert")).toHaveTextContent("Only an owner can do this.");
  });
});

describe("the side bar where the window is narrow", () => {
  const side = () => document.querySelector(".manager-slot");
  const covers = () => side().classList.contains("manager-slot--over") && screen.queryByRole("dialog", { name: "Manager" }) !== null;

  it("covers the page up to the bar's own width more while the bar is shown", async () => {
    const resize = stubWidth(1193);
    window.localStorage.setItem("foreman.dashboard.manager.open", "true");
    renderApp(PROJECT, createFakeFetch(routes()));
    await inBar();
    expect(covers()).toBe(false);
    act(() => resize(1192));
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

  it("lists each project with what it does and what needs the person", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    const { trigger, list } = await open();
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(within(list).getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")])).toEqual([
      ["Foreman, Working on FOR-13 Develop, 2 need you", PROJECT],
      ["Other project, Not started", "/dashboard/projects/other"],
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
    expect(await inBar("Other project")).toBeInTheDocument();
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
    fireEvent.click(menuButton());
    await inBar();
    return utils;
  };
  let resize;
  beforeEach(() => {
    resize = stubWidth(390);
  });

  it("is a drawer opened from the top bar, with the entries of the wide one", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    expect(document.querySelector(".bar")).toBeNull();
    expect(await frame().findByRole("heading", { level: 1, name: "Sprints" })).toBeInTheDocument();
    fireEvent.click(menuButton());
    expect(drawer()).toHaveAttribute("aria-modal", "true");
    expect(within(drawer()).getByRole("button", { name: "Close the menu" })).toHaveFocus();
    expect(document.body.style.overflow).toBe("hidden");
    expect(entries(await inBar())).toEqual(PROJECT_ENTRIES);
    expect(within(drawer()).getByRole("link", { name: "Foreman" })).toHaveAttribute("href", "/dashboard");
    // Tab stays inside.
    within(drawer()).getByRole("button", { name: /^You/ }).focus();
    fireEvent.keyDown(document.activeElement, { key: "Tab" });
    expect(within(drawer()).getByRole("button", { name: "Close the menu" })).toHaveFocus();
  });

  it("has the workspace's entries on a workspace page", async () => {
    renderApp("/dashboard/settings", createFakeFetch(routes()));
    fireEvent.click(menuButton());
    await waitFor(() => expect(entries(bar("Workspace"))).toEqual(WORKSPACE_ENTRIES));
  });

  it("gives its button's place to the way back on a page inside another", async () => {
    renderApp("/dashboard/sprints/sprint-56", createFakeFetch(routes()));
    expect(await screen.findByRole("link", { name: "Back to Sprints" })).toHaveAttribute("href", PROJECT);
    expect(screen.queryByRole("button", { name: "Open the menu" })).toBeNull();
  });

  it("leaves the state and the actions to the page's first line", async () => {
    renderApp(PROJECT, createFakeFetch(routes()));
    expect(await within(screen.getByRole("main")).findByRole("button", { name: "Pause" })).toBeInTheDocument();
    expect(frame().queryByRole("button", { name: "Pause" })).toBeNull();
  });

  it.each([
    ["its ×", () => fireEvent.click(screen.getByRole("button", { name: "Close the menu" }))],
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

  it("stays while the switcher is open, and Escape closes the switcher before it", async () => {
    await openDrawer();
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
});
