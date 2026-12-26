import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../testing/fakeApi";
import { stubWidth } from "../testing/phone";
import { projectRoutes } from "../testing/projectFixture";
import { note, resourceRoutes } from "../testing/resourcesFixture";
import { sprintRoutes } from "../testing/sprintFixture";
import { taskDetail, taskRoutes } from "../testing/taskFixture";

const PROJECT = "/dashboard/projects/foreman";
const ACTIVITY = `${PROJECT}/activity`;
const API = "GET /api/v1";
const backlogOf = (project) => `${API}/projects/${project}/backlog?status=filed&status=accepted&status=declined&limit=200&offset=0`;
const ABOUT_PROJECT = { kind: "project", id: null, name: null, worker_name: null };

const TASK = taskDetail({ id: "t-246", task_key: "FOR-246", title: "Merges are taken one at a time", project_id: "foreman", status: "done" });
const FINDING = {
  id: "f-62",
  project_id: "foreman",
  finding_key: "FOR-F62",
  title: "A merge is lost on restart",
  severity: "S2",
  state: "declined",
  state_words: "declined",
  source: "agent",
  found_at: {},
  escape: {},
  detail: "It is lost.",
};
const NOTES = [
  note("FOR-N3", { about: ABOUT_PROJECT, state: "kept", text: "Merge after ten" }),
  note("FOR-N4", { about: ABOUT_PROJECT, state: "ended", text: "Old advice" }),
];
const FOREMAN_TASKS = {
  sprints: [
    { id: "sprint-5", title: "Sprint 5: early", status: "completed" },
    { id: "sprint-56", title: "Sprint 56: engine truthfulness", status: "active" },
  ],
  tasks: [
    { id: "t-246", key: "FOR-246", title: TASK.title, status: "done" },
    { id: "t-12", key: "FOR-12", title: "Tests of what merges", status: "in_progress" },
    { id: "t-13", key: "FOR-13", title: "Merges wait for tests", status: "todo" },
  ],
};
const FILED = { id: "t-300", task_key: "FOR-300", title: "Say why a merge waits", status: "triage" };
const OTHER_TASKS = { sprints: [], tasks: [{ id: "o-1", key: "OTH-1", title: "Merge the two lists", status: "todo" }] };

/** Answers a paged search as the server does: rows whose title or key holds `q`. */
function searched(routes, project, words) {
  for (const q of words) {
    const has = (row) => `${row.title} ${row.finding_key}`.toLowerCase().includes(q.toLowerCase());
    const findings = project === "foreman" ? [FINDING].filter(has) : [];
    const text = encodeURIComponent(q);
    routes[`${API}/projects/${project}/findings?q=${text}&limit=200&offset=0`] = { findings, total: findings.length };
  }
}

function routes(extra = {}) {
  const all = {
    ...resourceRoutes(),
    ...taskRoutes(),
    ...sprintRoutes(),
    ...projectRoutes(),
    [`${API}/tasks/FOR-246`]: TASK,
    [`${API}/tasks/t-246`]: TASK,
    [`${API}/projects/foreman/findings/FOR-F62`]: FINDING,
    [`${API}/projects/foreman/notes/FOR-N3`]: NOTES[0],
    [`${API}/projects/foreman/notes/FOR-N4`]: NOTES[1],
    [`${API}/projects/foreman/notes`]: { notes: NOTES },
    [`${API}/projects/other/notes`]: { notes: [] },
    [backlogOf("foreman")]: { tasks: [FILED], total: 1 },
    [backlogOf("other")]: { tasks: [], total: 0 },
    [`${API}/projects/foreman/tasks`]: FOREMAN_TASKS,
    [`${API}/projects/other/tasks`]: OTHER_TASKS,
  };
  searched(all, "foreman", ["merge", "merges", "tests", "zzz", "sprint"]);
  searched(all, "other", ["merge", "merges", "tests", "zzz", "sprint"]);
  return { ...all, ...extra };
}

const field = () => screen.getByRole("searchbox", { name: "Find by key or title" });
const search = () => screen.getByRole("search");
const main = () => screen.getByRole("main");
const type = (text) => fireEvent.change(field(), { target: { value: text } });
const press = (key, options = {}) => fireEvent.keyDown(document.activeElement, { key, ...options });
const path = () => `${window.location.pathname}${window.location.search}`;
const found = () => within(search()).queryAllByRole("link");
const says = (text) => waitFor(() => expect(within(search()).getByRole("status")).toHaveTextContent(text));

async function open(address = ACTIVITY, extra) {
  const fetchImpl = createFakeFetch(routes(extra));
  const view = renderApp(address, fetchImpl);
  await screen.findByRole("button", { name: "Project: Foreman. Change project" });
  return { ...view, fetchImpl };
}

beforeEach(() => window.localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("a key in the find field", () => {
  it.each([
    ["FOR-246", "/dashboard/tasks/t-246"],
    [" for-246 ", "/dashboard/tasks/t-246"],
    ["FOR-F62", `${PROJECT}/findings?finding=FOR-F62`],
    ["for-n3", `${PROJECT}/notes?note=FOR-N3`],
    ["Sprint 5", "/dashboard/sprints/sprint-5"],
  ])("%s and Enter, pressed at once, opens it and leaves the focus on the page", async (key, address) => {
    await open();
    press("/");
    type(key);
    press("Enter");
    await waitFor(() => expect(path()).toBe(address));
    expect(field()).toHaveValue("");
    expect(found()).toEqual([]);
    if (!key.includes("n3")) expect(main()).toHaveFocus();
  });

  it("does not open anything before Enter: FOR-24 begins FOR-246", async () => {
    await open();
    type("FOR-246");
    await says("1 match.");
    expect(found()[0]).toHaveTextContent("FOR-246 Merges are taken one at a time, Task, done");
    expect(path()).toBe(ACTIVITY);
  });

  it.each(["FOR-999", "SEC-1", "FOR-F999", "SEC-N1"])("says %s, which is nobody's or in a project not seen, in the same words", async (key) => {
    await open();
    press("/");
    type(key);
    press("Enter");
    await says(`Nothing has the key ${key}.`);
    expect(path()).toBe(ACTIVITY);
    expect(field()).toHaveFocus();
  });

  it("lists a key that two projects have, this project's first", async () => {
    const both = { tasks: [{ id: "o-77", key: "FOR-77", title: "Theirs", status: "todo" }], sprints: [] };
    const { fetchImpl } = await open(ACTIVITY, {
      [`${API}/tasks/FOR-77`]: reply(400, { error: "The key FOR-77 is in several projects.", code: "invalid_request" }),
      [`${API}/projects/foreman/tasks`]: { sprints: [], tasks: [{ id: "t-77", key: "FOR-77", title: "Ours", status: "todo" }] },
      [`${API}/projects/other/tasks`]: both,
    });
    type("FOR-77");
    await says("2 matches.");
    expect(found().map((link) => link.getAttribute("href"))).toEqual(["/dashboard/tasks/t-77", "/dashboard/tasks/o-77"]);
    expect(fetchImpl.calls.filter((call) => call.url === "/api/v1/tasks/FOR-77")).toHaveLength(1);
  });

  it("says why when the server cannot answer, and does not call it unknown", async () => {
    await open(ACTIVITY, { [`${API}/tasks/FOR-246`]: reply(500, { error: "Internal error.", code: "internal_error" }) });
    type("FOR-246");
    expect(await within(search()).findByRole("alert")).toHaveTextContent("Internal error.");
    expect(within(search()).getByRole("status")).toBeEmptyDOMElement();
  });
});

describe("words in the find field", () => {
  it("list matching titles as links, the current project's first and the closest first", async () => {
    await open();
    type("merge");
    await says("7 matches.");
    const [ours, theirs] = within(search()).getAllByRole("list");
    expect(ours).toHaveAccessibleName("Foreman");
    expect(within(ours).getAllByRole("link").map((link) => link.textContent)).toEqual([
      "FOR-246 Merges are taken one at a time, Task, done",
      "FOR-13 Merges wait for tests, Task, to do",
      "FOR-N3 Merge after ten, Note, kept",
      "FOR-300 Say why a merge waits, Task, filed",
      "FOR-12 Tests of what merges, Task, in progress",
      "FOR-F62 A merge is lost on restart, Finding, declined",
    ]);
    expect(theirs).toHaveAccessibleName("Other project");
    expect(within(theirs).getByRole("link")).toHaveAttribute("href", "/dashboard/tasks/o-1");
  });

  it("puts the page's own project first", async () => {
    renderApp("/dashboard/projects/other", createFakeFetch(routes()));
    await screen.findByRole("button", { name: "Project: Other project. Change project" });
    type("merge");
    await says("7 matches.");
    expect(found()[0]).toHaveTextContent("OTH-1");
  });

  it("find a title that has each of them, in any order", async () => {
    await open();
    type("tests  merges");
    await says("2 matches.");
    expect(found().map((link) => link.getAttribute("href"))).toEqual(["/dashboard/tasks/t-13", "/dashboard/tasks/t-12"]);
  });

  it("are walked and opened with the keyboard alone", async () => {
    await open();
    press("k", { ctrlKey: true });
    expect(field()).toHaveFocus();
    type("merge");
    await says("7 matches.");
    press("ArrowDown");
    expect(found()[0]).toHaveFocus();
    press("ArrowUp");
    expect(field()).toHaveFocus();
    press("ArrowUp");
    expect(found().at(-1)).toHaveFocus();
    press("ArrowDown");
    press("Enter");
    await waitFor(() => expect(path()).toBe("/dashboard/tasks/t-246"));
    expect(main()).toHaveFocus();
  });

  it("marks the page the person is on", async () => {
    await open("/dashboard/tasks/t-246");
    type("merge");
    await says("7 matches.");
    expect(within(search()).getByRole("link", { current: "page" })).toHaveTextContent("FOR-246");
  });

  it("says so when no title has them, and Enter goes nowhere", async () => {
    await open();
    press("/");
    type("zzz");
    await says("No title has “zzz”.");
    press("Enter");
    expect(path()).toBe(ACTIVITY);
  });

  it("shows what there is before the backlog has answered, and what is in it when it has", async () => {
    let answer;
    await open(ACTIVITY, { [backlogOf("foreman")]: () => new Promise((resolve) => (answer = resolve)) });
    type("merge");
    await waitFor(() => expect(found()).toHaveLength(5));
    expect(within(search()).getByRole("status")).not.toHaveTextContent("matches");
    act(() => answer({ tasks: [FILED], total: 1 }));
    await says("7 matches.");
  });

  it("keep the focused result in the list when the backlog's answer would push it out", async () => {
    // Eight tasks fill the list; each of the backlog's three begins with the word, so is closer.
    const tasks = Array.from({ length: 8 }, (_, index) => ({ id: `r${index}`, key: `FOR-${20 - index}`, title: `A review ${index}`, status: "done" }));
    const closer = [31, 32, 33].map((number) => ({ id: `b${number}`, task_key: `FOR-${number}`, title: `Review ${number}`, status: "todo" }));
    const routesOf = { [`${API}/projects/foreman/tasks`]: { sprints: [], tasks } };
    searched(routesOf, "foreman", ["review"]);
    searched(routesOf, "other", ["review"]);
    let answer;
    await open(ACTIVITY, { ...routesOf, [backlogOf("foreman")]: () => new Promise((resolve) => (answer = resolve)) });
    press("/");
    type("review");
    await waitFor(() => expect(found()).toHaveLength(8));
    press("ArrowUp");
    const last = found()[7];
    expect(last).toHaveFocus();
    expect(last).toHaveTextContent("A review 7");

    act(() => answer({ tasks: closer, total: 3 }));
    await says("11 matches.");
    expect(last).toBeInTheDocument();
    expect(last).toHaveFocus();
    expect(found()).toHaveLength(8);
    expect(found()[0]).toHaveTextContent("Review 33");
    press("ArrowUp");
    expect(found()[6]).toHaveFocus();
    press("ArrowDown");
    // Enter on a link is a click, which jsdom leaves to the test.
    fireEvent.click(document.activeElement);
    await waitFor(() => expect(path()).toBe("/dashboard/tasks/r7"));
  });

  it("give the focus to the field when the focused result is no longer found", async () => {
    const { fetchImpl } = await open();
    type("merge");
    await says("7 matches.");
    act(() => found().at(-1).focus());
    expect(document.activeElement).toHaveTextContent("OTH-1");
    // The person is no longer in the other project.
    const seen = fetchImpl.routes[`${API}/workspace`];
    fetchImpl.routes[`${API}/workspace`] = { ...seen, projects: seen.projects.filter((project) => project.id === "foreman") };
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await says("6 matches.");
    expect(field()).toHaveFocus();
    press("Escape");
    expect(found()).toEqual([]);
  });

  it("asks once for what it reads whole, and for nothing until something is typed", async () => {
    const { fetchImpl } = await open();
    const asked = (url) => fetchImpl.calls.filter((call) => call.url === url).length;
    press("/");
    expect(asked("/api/v1/projects/foreman/tasks")).toBe(0);
    type("merge");
    await says("7 matches.");
    type("merges");
    await says("3 matches.");
    expect(asked("/api/v1/projects/foreman/tasks")).toBe(1);
    expect(asked("/api/v1/projects/foreman/notes")).toBe(1);
    expect(asked(backlogOf("foreman").replace("GET ", ""))).toBe(1);
  });

  it("list eight of a project at most, and say how many there are", async () => {
    const tasks = Array.from({ length: 20 }, (_, index) => ({ id: `m${index}`, key: `FOR-${index + 1}`, title: `Merge ${index}`, status: "done" }));
    await open(ACTIVITY, { [`${API}/projects/foreman/tasks`]: { sprints: [], tasks } });
    type("merge");
    await says("24 matches.");
    expect(within(within(search()).getByRole("list", { name: "Foreman" })).getAllByRole("link")).toHaveLength(8);
    expect(within(search()).getByText("8 of 23. More words narrow it.")).toBeInTheDocument();
  });
});

describe("the find field's keys", () => {
  it("never take a key typed in a field", async () => {
    await open(`${PROJECT}/findings`, {
      [`${API}/projects/foreman/findings?limit=50&offset=0`]: { findings: [FINDING], total: 1, can_decide: true },
    });
    const filter = screen.getByRole("searchbox", { name: "Filter findings" });
    for (const element of [filter, screen.getByRole("combobox", { name: "Filter by state" })]) {
      act(() => element.focus());
      // fireEvent answers whether the browser is left to type the key.
      expect(press("/")).toBe(true);
      expect(press("k", { ctrlKey: true })).toBe(true);
      expect(element).toHaveFocus();
    }
    act(() => field().focus());
    expect(press("/")).toBe(true);
  });

  it("open it from a control that takes no text, and leave other presses alone", async () => {
    await open();
    const hide = screen.getByRole("button", { name: "Hide the bar" });
    act(() => hide.focus());
    for (const options of [{ key: "/", ctrlKey: true }, { key: "k" }, { key: "K", ctrlKey: true, shiftKey: true }, { key: "/", altKey: true }]) {
      expect(fireEvent.keyDown(hide, options)).toBe(true);
    }
    expect(hide).toHaveFocus();
    expect(press("/", { shiftKey: true })).toBe(false);
    expect(field()).toHaveFocus();
    act(() => hide.focus());
    expect(press("k", { metaKey: true })).toBe(false);
    expect(field()).toHaveFocus();
  });

  it("are left alone while a dialog is open", async () => {
    await open(PROJECT);
    const opener = await screen.findByRole("button", { name: /New sprint/ });
    fireEvent.click(opener);
    const dialog = await screen.findByRole("dialog");
    const close = within(dialog).getByRole("button", { name: /Close/ });
    act(() => close.focus());
    expect(press("/")).toBe(true);
    expect(close).toHaveFocus();
  });

  it("Escape empties the field, then goes back to where the person was", async () => {
    await open();
    const link = screen.getByRole("link", { name: "Activity" });
    act(() => link.focus());
    press("/");
    type("merge");
    await says("7 matches.");
    press("ArrowDown");
    press("Escape");
    expect(field()).toHaveValue("");
    expect(field()).toHaveFocus();
    expect(found()).toEqual([]);
    press("Escape");
    expect(link).toHaveFocus();
  });

  it("closes the list on a click or a focus outside it", async () => {
    await open();
    type("merge");
    await says("7 matches.");
    fireEvent.mouseDown(main());
    expect(found()).toEqual([]);
    act(() => field().focus());
    expect(found()).toHaveLength(7);
    act(() => screen.getByRole("link", { name: "Activity" }).focus());
    expect(found()).toEqual([]);
  });
});

describe("the find field where the bar is not shown", () => {
  it("lays a hidden bar over the page while it is used, and still remembers it hidden", async () => {
    window.localStorage.setItem("foreman.dashboard.bar.hidden", "true");
    renderApp(ACTIVITY, createFakeFetch(routes()));
    await screen.findAllByRole("table", { name: /^Activity, / });
    expect(screen.queryByRole("search")).toBeNull();
    press("/");
    expect(field()).toHaveFocus();
    expect(document.querySelector(".bar")).toHaveClass("bar--over");
    press("Escape");
    expect(document.querySelector(".bar")).toBeNull();
    expect(screen.getByRole("button", { name: "Show the bar" })).toHaveFocus();

    press("/");
    await screen.findByRole("button", { name: "Project: Foreman. Change project" });
    type("FOR-246");
    press("Enter");
    await waitFor(() => expect(path()).toBe("/dashboard/tasks/t-246"));
    expect(document.querySelector(".bar")).toBeNull();
    expect(main()).toHaveFocus();
    expect(window.localStorage.getItem("foreman.dashboard.bar.hidden")).toBe("true");

    press("/");
    act(() => screen.getByRole("button", { name: "Show the bar" }).focus());
    expect(document.querySelector(".bar")).toBeNull();
  });

  it("is the first row of a phone's drawer, which a choice or Escape closes", async () => {
    stubWidth(390);
    renderApp(ACTIVITY, createFakeFetch(routes()));
    await screen.findAllByRole("table", { name: /^Activity, / });
    press("k", { ctrlKey: true });
    const drawer = screen.getByRole("dialog", { name: "Menu" });
    expect(within(drawer).getByRole("searchbox")).toHaveFocus();
    await within(drawer).findByRole("button", { name: "Project: Foreman. Change project" });
    type("merge");
    await says("7 matches.");
    press("Escape");
    expect(drawer).toBeInTheDocument();
    press("Escape");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Open the menu" })).toHaveFocus();

    press("/");
    type("FOR-F62");
    press("Enter");
    await waitFor(() => expect(path()).toBe(`${PROJECT}/findings?finding=FOR-F62`));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(main()).toHaveFocus();
  });
});

describe("where a found finding or note is shown", () => {
  it("shows the finding alone, open, and the whole list from there", async () => {
    await open(`${PROJECT}/findings?finding=FOR-F62`, {
      [`${API}/projects/foreman/findings?limit=50&offset=0`]: { findings: [FINDING, { ...FINDING, id: "f-1", finding_key: "FOR-F1", title: "Another" }], total: 2 },
    });
    expect(await screen.findByRole("button", { name: FINDING.title })).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByText("It is lost.")).toBeInTheDocument();
    const all = screen.getByRole("link", { name: "Show every finding" });
    act(() => all.focus());
    fireEvent.click(all);
    expect(await screen.findByRole("button", { name: "Another" })).toBeInTheDocument();
    expect(path()).toBe(`${PROJECT}/findings`);
    expect(screen.getByRole("searchbox", { name: "Filter findings" })).toHaveFocus();
  });

  it("goes to the note's row, and opens the earlier notes for one that has ended", async () => {
    await open(`${PROJECT}/notes?note=FOR-N3`);
    const row = (text) => screen.getByText(`“${text}”`).closest("li");
    await waitFor(() => expect(row("Merge after ten")).toHaveFocus());
    expect(row("Merge after ten")).toHaveAttribute("aria-current", "true");
    expect(screen.queryByText("“Old advice”")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Machines" }));
    act(() => field().focus());
    type("FOR-N4");
    press("Enter");
    await waitFor(() => expect(row("Old advice")).toHaveFocus());
    expect(row("Merge after ten")).not.toHaveAttribute("aria-current");
  });
});

describe("a key where a task's address has its id", () => {
  it.each(["", "/timeline", "/changes", "/checks", "/activity?run=r-1"])("leads /dashboard/tasks/FOR-246%s to the same tab at the task's own address", async (tab) => {
    const steps = window.history.length;
    await open(`/dashboard/tasks/FOR-246${tab}`);
    await waitFor(() => expect(path()).toBe(`/dashboard/tasks/t-246${tab}`));
    // It takes the place of the one with the key: Back does not return to it.
    expect(window.history.length).toBe(steps);
    const crumbs = screen.getByRole("navigation", { name: "Where you are" });
    expect(await within(crumbs).findByText("FOR-246")).toBeInTheDocument();
  });

  it("is the not-found page for a key nothing has", async () => {
    await open("/dashboard/tasks/FOR-999/checks");
    expect(await screen.findByRole("heading", { name: "Nothing is at this address" })).toBeInTheDocument();
  });

  it("lists each on that tab when several projects have the key", async () => {
    await open("/dashboard/tasks/FOR-77/checks", {
      [`${API}/tasks/FOR-77`]: reply(400, { error: "The key FOR-77 is in several projects.", code: "invalid_request" }),
      [`${API}/projects/foreman/tasks`]: { sprints: [], tasks: [{ id: "t-77", key: "FOR-77", title: "Ours", status: "todo" }] },
      [`${API}/projects/other/tasks`]: { sprints: [], tasks: [{ id: "o-77", key: "FOR-77", title: "Theirs", status: "todo" }] },
    });
    expect(await screen.findByRole("link", { name: /Ours/ })).toHaveAttribute("href", "/dashboard/tasks/t-77/checks");
    expect(screen.getByRole("link", { name: /Theirs/ })).toHaveAttribute("href", "/dashboard/tasks/o-77/checks");
  });
});

describe("the address of a key alone", () => {
  it.each([
    ["FOR-246", "/dashboard/tasks/t-246"],
    ["for-246", "/dashboard/tasks/t-246"],
    ["FOR-F62", `${PROJECT}/findings?finding=FOR-F62`],
    ["FOR-N3", `${PROJECT}/notes?note=FOR-N3`],
  ])("/dashboard/%s leads to its page, which takes its place in the history", async (key, address) => {
    const before = window.history.length;
    await open(`/dashboard/${key}`);
    await waitFor(() => expect(path()).toBe(address));
    expect(window.history.length).toBe(before);
  });

  it.each(["FOR-999", "SEC-1", "SEC-F1"])("/dashboard/%s is the not-found page", async (key) => {
    await open(`/dashboard/${key}`);
    expect(await screen.findByRole("heading", { name: "Nothing is at this address" })).toBeInTheDocument();
    expect(path()).toBe(`/dashboard/${key}`);
  });

  it("lists each when several projects have the key", async () => {
    await open("/dashboard/FOR-77", {
      [`${API}/tasks/FOR-77`]: reply(400, { error: "In several projects.", code: "invalid_request" }),
      [`${API}/projects/foreman/tasks`]: { sprints: [], tasks: [{ id: "t-77", key: "FOR-77", title: "Ours", status: "todo" }] },
      [`${API}/projects/other/tasks`]: { sprints: [], tasks: [{ id: "o-77", key: "FOR-77", title: "Theirs", status: "todo" }] },
    });
    expect(await screen.findByRole("heading", { name: "FOR-77 is in several projects" })).toBeInTheDocument();
    expect(within(main()).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(["/dashboard/tasks/t-77", "/dashboard/tasks/o-77"]);
  });

  it("says why when the server cannot answer", async () => {
    await open("/dashboard/FOR-246", { [`${API}/tasks/FOR-246`]: reply(500, { error: "Internal error.", code: "internal_error" }) });
    expect(await within(main()).findByRole("alert")).toHaveTextContent("Internal error.");
  });
});
