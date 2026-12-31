import { readFileSync } from "node:fs";
import { join } from "node:path";

import { cleanup as cleanupApp, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { stubWidth } from "../../testing/phone";
import { backlogTask } from "../../testing/projectFixture";
import {
  ACCEPTED_URL,
  FINDINGS_URL,
  NEEDS_YOU_URL,
  SPRINT_URL,
  sprintPayload,
  sprintRoutes,
  PROBLEM_STEPS_URL,
  sprintRun,
  STEPS_URL,
  TASKS,
  taskPayload,
} from "../../testing/sprintFixture";
import { MERGE_ITEM, on, work } from "../../testing/workspaceFixture";

async function renderSprint(path = "/dashboard/sprints/sprint-56", routes = sprintRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp(path, fetchImpl);
  await screen.findByRole("heading", { level: 1, name: "Sprint 56: engine truthfulness" });
  return { ...utils, fetchImpl };
}

function calls(fetchImpl, method, url) {
  return fetchImpl.calls.filter((call) => call.method === method && call.url === url);
}

/** The keys of a list's rows, in order; none where the list is not there. */
function rowKeys(list) {
  const table = screen.queryByRole("table", { name: list });
  if (!table) return [];
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("cell")[1].textContent);
}

/** What a task's row says, cell by cell. */
const rowCells = (key) => within(screen.getByText(key).closest("tr")).getAllByRole("cell").map((cell) => cell.textContent);

/** Open the menu that says List or Board, and give its two links. */
function viewMenu() {
  fireEvent.click(screen.getByRole("button", { name: /^View: / }));
  return within(screen.getByRole("menu", { name: "View" }));
}

/** Edit is under More, with what is done to a sprint less often. */
async function openEdit() {
  fireEvent.click(screen.getByRole("button", { name: "More" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: "Edit sprint" }));
}

/** The top bar, with the sprint's state and what may be done. */
const topBar = () => within(screen.getByRole("banner"));

describe("the sprint page head", () => {
  it("shows title, goal, what is done, since when, and spend", async () => {
    await renderSprint();
    // The goal under the title, and the details beside the list under their heading.
    expect(within(screen.getByRole("group", { name: "Goal" })).getByText("What the engine records is what happened.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 2, name: "Sprint" })).toBeInTheDocument();
    const summary = screen.getByText("Spend", { selector: "dt" }).closest("dl");
    expect(summary).toHaveTextContent(/Done\s*1 of 5/);
    expect(summary).toHaveTextContent(/Started\s*11 Nov/);
    expect(summary).toHaveTextContent("$1.31, 28.5K tokens");
    // The state of an active sprint is the top bar's.
    expect(within(summary).queryByText("State")).toBeNull();
    // Nothing about Foreman starting tasks where a user plans them all.
    expect(summary).not.toHaveTextContent(/Started by Foreman/);
  });

  it("says who decides, the workflow, and the limit its spend is of", async () => {
    const routes = sprintRoutes();
    routes["GET /api/v1/projects/foreman/settings"] = {
      effective: { cost_limit_per_sprint_usd: 150, merge_approval: "auto", sprint_completion: "human" },
    };
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    const details = screen.getByRole("region", { name: "Sprint" });
    await waitFor(() => expect(details).toHaveTextContent("$1.31 of $150.00, 28.5K tokens"));
    expect(details).toHaveTextContent(/Merges\s*Foreman/);
    expect(details).toHaveTextContent(/Finishing\s*A user/);
    expect(await within(details).findByRole("link", { name: "Development" })).toHaveAttribute(
      "href",
      "/dashboard/projects/foreman/settings/workflow",
    );
  });

  it("says how many tasks Foreman started itself where the project lets it", async () => {
    await renderSprint(
      "/dashboard/sprints/sprint-56",
      sprintRoutes({ sprint: sprintPayload({ picks_own_tasks: true, started_by_foreman: 2, foreman_limit: 5 }) }),
    );
    expect(screen.getByText("Started by Foreman").closest("div")).toHaveTextContent("2 of 5");
  });

  it.each([1440, 390])("has the way back in the top bar and its title whole on the page, over the goal, at %ipx", async (width) => {
    if (width === 390) stubWidth(390);
    const title = "Say what every step of every task did and what it rested on, in words a person who was away for weeks can follow at once";
    expect(title).toHaveLength(120);
    renderApp("/dashboard/sprints/sprint-56", createFakeFetch(sprintRoutes({ sprint: sprintPayload({ title }) })));
    const heading = await screen.findByRole("heading", { level: 1, name: title });
    expect(within(screen.getByRole("main")).getByRole("heading", { level: 1 })).toBe(heading);
    expect(heading.compareDocumentPosition(screen.getByRole("group", { name: "Goal" })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const path = await topBar().findByRole("navigation", { name: "Where you are" });
    expect(path).toHaveTextContent(/^Back to Sprints$/);
    expect(within(path).getByRole("link")).toHaveAttribute("href", "/dashboard/projects/foreman");
    expect(topBar().queryByText(title)).toBeNull();
    vi.unstubAllGlobals();
  });
});

describe("the view menu", () => {
  it("is two links; the board has the page's width, and the details stand beside the list", async () => {
    const { unmount } = await renderSprint();
    expect(screen.getByRole("button", { name: "View: List" })).toBeInTheDocument();
    const menu = viewMenu();
    expect(menu.getByRole("menuitem", { name: "List" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    expect(menu.getByRole("menuitem", { name: "List" })).toHaveAttribute("aria-current", "page");
    expect(menu.getByRole("menuitem", { name: "Board" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56/board");
    const details = () => screen.getByRole("region", { name: "Sprint" });
    await waitFor(() => expect(details()).toHaveTextContent("Development"));
    const listDetails = details().textContent;
    unmount();

    await renderSprint("/dashboard/sprints/sprint-56/board");
    expect(screen.getByRole("button", { name: "View: Board" })).toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "Goal" })).getByText("What the engine records is what happened.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Sprint" })).toBeNull();
    expect(screen.getByRole("button", { name: "Add from backlog" })).toBeInTheDocument();
    // Tasks is the current tab in both views; the activity is a tab of its own.
    const tabs = screen.getByRole("navigation", { name: "Sprint" });
    expect(within(tabs).getByRole("link", { name: /^Tasks/ })).toHaveAttribute("aria-current", "page");
    expect(within(tabs).getByRole("link", { name: "Activity" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56/activity");
    expect(screen.queryByRole("table", { name: /^Activity/ })).toBeNull();
    fireEvent.click(viewMenu().getByRole("menuitem", { name: "List" }));
    await screen.findByRole("region", { name: "Sprint" });
    await waitFor(() => expect(details().textContent).toBe(listDetails));
  });

  it("switches by clicking, without leaving the page", async () => {
    await renderSprint();
    fireEvent.click(viewMenu().getByRole("menuitem", { name: "Board" }));
    expect(await screen.findByRole("region", { name: "To do" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/dashboard/sprints/sprint-56/board");
  });
});

describe("the list", () => {
  const minutesAgo = (minutes) => new Date(Date.now() - minutes * 60_000).toISOString();

  it("is three lists: under way, to do in the order it runs, and done", async () => {
    await renderSprint();
    expect(rowKeys("Under way")).toEqual(["FOR-13", "FOR-14"]);
    expect(rowKeys("To do")).toEqual(["FOR-17", "FOR-18"]);
    expect(rowKeys("Done")).toEqual(["FOR-10"]);
    expect(screen.getByRole("heading", { level: 2, name: /^Under way/ })).toHaveTextContent("Under way 2");
    // A list with no task is not there.
    expect(screen.queryByRole("heading", { name: /^Cancelled/ })).toBeNull();
  });

  it("says of a task under way its state, its step and what it does, where, for how long and its spend", async () => {
    await renderSprint(
      "/dashboard/sprints/sprint-56",
      sprintRoutes({
        tasks: [
          taskPayload("t1", "FOR-1", "in_progress", {
            workflow_current_step: "develop",
            task_type: "feature",
            step_running: true,
            running: { started_at: minutesAgo(22), worker: "server-2", worker_seen_at: minutesAgo(0), queued: null, last: { path: "src/tickets/layout.ts" } },
            totals: { run_count: 3, total_cost_usd: 5.42 },
          }),
          TASKS[3],
        ],
      }),
    );
    expect(rowCells("FOR-1")).toEqual(["Running", "FOR-1", "Title of FOR-1Develop, editing src/tickets/layout.ts", "Feature", "server-2", "22 min", "$5.42"]);
    expect(rowCells("FOR-14").slice(0, 3)).toEqual(["Needs you", "FOR-14", "Title of FOR-14Waits for merge approval"]);
  });

  it("says of a task done when it merged, what it changed, how long it took and its spend", async () => {
    const at = (day) => new Date(2025, 0, day, 12, 0).toISOString();
    const done = (id, key, day, fields = {}) =>
      taskPayload(id, key, "done", { task_type: "fix", finished: { how: "merged", by: null, at: at(day), sha: "aaaaaaa1111" }, ...fields });
    await renderSprint(
      "/dashboard/sprints/sprint-56",
      sprintRoutes({
        tasks: [
          done("t1", "FOR-1", 7),
          done("t2", "FOR-2", 8, { took_ms: 44 * 60_000, lines: { added: 212, removed: 64 }, totals: { run_count: 4, total_cost_usd: 6.3 } }),
          taskPayload("t3", "FOR-3", "cancelled"),
        ],
      }),
    );
    // Each list has the same columns, so that they stand under one another.
    expect(rowCells("FOR-3")).toHaveLength(rowCells("FOR-2").length);
    // The latest first, and a cancelled one in a list of its own.
    expect(rowKeys("Done")).toEqual(["FOR-2", "FOR-1"]);
    expect(rowKeys("Cancelled")).toEqual(["FOR-3"]);
    const cells = rowCells("FOR-2");
    expect(cells[0]).toMatch(/^8 Jan 2025/);
    expect(cells.slice(1, 4)).toEqual(["FOR-2", "Title of FOR-2", "Fix"]);
    expect(cells[4]).toMatch(/212.*64/);
    expect(cells.slice(5)).toEqual(["44 min", "$6.30"]);
  });

  it("says of a task to do its place and what it waits for", async () => {
    await renderSprint(
      "/dashboard/sprints/sprint-56",
      sprintRoutes({ tasks: [taskPayload("t1", "FOR-1", "todo"), taskPayload("t2", "FOR-2", "todo", { waits_for: ["FOR-1"], task_type: "docs" })] }),
    );
    expect(rowCells("FOR-1").slice(0, 4)).toEqual(["1st", "FOR-1", "Title of FOR-1", ""]);
    // Under its title, so that no column of waits narrows every title (02-sprint.html).
    expect(rowCells("FOR-2").slice(0, 4)).toEqual(["2nd", "FOR-2", "Title of FOR-2After FOR-1", "Docs"]);
  });

  it("sets a finished task's row quieter, and leads there from anywhere on a row", async () => {
    await renderSprint();
    const row = (key) => screen.getByText(key).closest("tr");
    expect(row("FOR-10")).toHaveClass("table__row--finished");
    expect(row("FOR-13")).not.toHaveClass("table__row--finished");
    fireEvent.click(within(row("FOR-17")).getByText("1st"));
    expect(window.location.pathname).toBe("/dashboard/tasks/t-q1");
  });

  it("says a task is running while a step of it runs, and what a user's hold makes of it", async () => {
    const at = "2026-11-02T14:02:00Z";
    const routes = sprintRoutes({
      tasks: [
        taskPayload("t1", "FOR-1", "in_progress", { workflow_current_step: "develop", step_running: true }),
        taskPayload("t2", "FOR-2", "in_progress", {
          workflow_current_step: "develop", step_running: true, hold: { scope: "task", kind: "pause", mode: "finish_step", by: "ana", at },
        }),
        taskPayload("t3", "FOR-3", "in_progress", {
          workflow_current_step: "test", hold: { scope: "task", kind: "pause", mode: "now", by: "ana", at },
        }),
        taskPayload("t4", "FOR-4", "todo", { hold: { scope: "sprint", kind: "block", mode: "finish_step", by: "ana", at, reason: "design review" } }),
      ],
    });
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    expect(rowCells("FOR-1")[0]).toBe("Running");
    expect(rowCells("FOR-2")[0]).toBe("Pausing");
    expect(rowCells("FOR-3")[0]).toBe("Stopped");
    expect(rowCells("FOR-3")[2]).toContain("Test, stopped by ana at 2 Nov");
    expect(rowCells("FOR-4")[2]).toBe("Title of FOR-4The sprint is blocked: design review");
  });

  it("says on each task what the engine's restart onto new code waits for", async () => {
    const start_wait = { reason: "new_code", waits_for: ["FOR-1"], waits_for_ids: ["t1"], paths: [], since: "2026-12-23T18:26:00Z", words: "" };
    await renderSprint(
      "/dashboard/sprints/sprint-56",
      sprintRoutes({
        tasks: [
          taskPayload("t1", "FOR-1", "in_progress", { workflow_current_step: "develop", step_running: true }),
          taskPayload("t2", "FOR-2", "todo", { start_wait }),
        ],
      }),
    );
    expect(rowCells("FOR-2")[2]).toBe("Title of FOR-2After FOR-1 and a restart");
  });
});

describe("what waits for a person", () => {
  const waiting = { ...MERGE_ITEM, sprint_id: "sprint-56" };
  const withOne = () => {
    const routes = sprintRoutes();
    routes[NEEDS_YOU_URL] = { items: [waiting], total: 1 };
    return routes;
  };

  it("stands first over the list, where it is approved, naming the commit, and the page is read again", async () => {
    const routes = withOne();
    routes["POST /api/v1/tasks/task-merge/approve"] = { status: "approved", next_step: "merge", engine_resident: false };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    const region = await screen.findByRole("region", { name: /^Needs you/ });
    expect(await within(region).findByText(MERGE_ITEM.task_title)).toBeInTheDocument();
    const lists = await screen.findAllByRole("table");
    for (const list of lists) expect(region.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole("complementary", { name: "Sprint details" })).not.toContainElement(region);
    const before = calls(fetchImpl, "GET", "/api/v1/sprints/sprint-56/tasks").length;
    fireEvent.click(within(region).getByRole("button", { name: /^Approve/ }));
    await waitFor(() => expect(calls(fetchImpl, "POST", "/api/v1/tasks/task-merge/approve")).toHaveLength(1));
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/task-merge/approve")[0].body).toEqual({ version: MERGE_ITEM.evidence.head_sha });
    await waitFor(() => expect(calls(fetchImpl, "GET", "/api/v1/sprints/sprint-56/tasks").length).toBeGreaterThan(before));
  });

  it("shows the API's sentence when an approval is refused", async () => {
    const routes = withOne();
    routes["POST /api/v1/tasks/task-merge/approve"] = reply(409, { error: "Tests are stale; run them again.", code: "conflict" });
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    fireEvent.click(await screen.findByRole("button", { name: /^Approve/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Tests are stale; run them again.");
  });

  it("stands over the list on a phone, only while something waits", async () => {
    stubWidth(390);
    await renderSprint("/dashboard/sprints/sprint-56", withOne());
    const region = await screen.findByRole("region", { name: /^Needs you/ });
    const list = screen.getByRole("table", { name: "Under way" });
    expect(region.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    vi.unstubAllGlobals();
  });
});

describe("the order of the tasks to do", () => {
  const ORDER = (id) => `POST /api/v1/tasks/${id}/order`;
  const three = () => sprintRoutes({ tasks: [taskPayload("t1", "FOR-1", "todo"), taskPayload("t2", "FOR-2", "todo"), taskPayload("t3", "FOR-3", "todo")] });

  it("is changed one place at a time, the focus staying on the moved row", async () => {
    const routes = three();
    routes[ORDER("t3")] = { id: "t3", todo_order: ["t1", "t3", "t2"] };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    expect(screen.queryByRole("button", { name: "Move FOR-3 sooner" })).toBeNull();
    const change = screen.getByRole("button", { name: "Change order" });
    fireEvent.click(change);
    expect(change).toHaveAttribute("aria-pressed", "true");
    // The API answers the next read with the order it wrote.
    routes["GET /api/v1/sprints/sprint-56/tasks"].tasks = ["t1", "t3", "t2"].map((id) => taskPayload(id, `FOR-${id.slice(1)}`, "todo"));
    fireEvent.click(screen.getByRole("button", { name: "Move FOR-3 sooner" }));
    await waitFor(() => expect(rowKeys("To do")).toEqual(["FOR-1", "FOR-3", "FOR-2"]));
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/t3/order")[0].body).toEqual({ direction: "up" });
    expect(screen.getByRole("button", { name: "Move FOR-3 sooner" })).toHaveFocus();
    expect(screen.getByText("FOR-3 is 2nd of 3")).toHaveAttribute("aria-live", "polite");

    // At the list's start the button stays, does nothing, and the focus goes to the other.
    routes[ORDER("t3")] = { id: "t3", todo_order: ["t3", "t1", "t2"] };
    routes["GET /api/v1/sprints/sprint-56/tasks"].tasks = ["t3", "t1", "t2"].map((id) => taskPayload(id, `FOR-${id.slice(1)}`, "todo"));
    fireEvent.click(screen.getByRole("button", { name: "Move FOR-3 sooner" }));
    await waitFor(() => expect(rowKeys("To do")).toEqual(["FOR-3", "FOR-1", "FOR-2"]));
    const sooner = screen.getByRole("button", { name: "Move FOR-3 sooner" });
    expect(sooner).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("button", { name: "Move FOR-3 later" })).toHaveFocus();
    fireEvent.click(sooner);
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/t3/order")).toHaveLength(2);
  });

  it("says why it could not be changed, and leaves the rows as they were", async () => {
    const routes = three();
    routes[ORDER("t2")] = reply(409, { error: "FOR-2 has started.", code: "conflict" });
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    fireEvent.click(screen.getByRole("button", { name: "Change order" }));
    fireEvent.click(screen.getByRole("button", { name: "Move FOR-2 later" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("FOR-2 has started.");
    expect(rowKeys("To do")).toEqual(["FOR-1", "FOR-2", "FOR-3"]);
  });

  it("is not offered for a single task", async () => {
    await renderSprint("/dashboard/sprints/sprint-56", sprintRoutes({ tasks: [taskPayload("t1", "FOR-1", "todo")] }));
    expect(screen.queryByRole("button", { name: "Change order" })).toBeNull();
  });
});

describe("beside the list", () => {
  const finding = (number, state, words, fields = {}) => ({
    id: `f-${number}`, finding_key: `FOR-F${number}`, title: `Finding ${number}`, severity: "S3", state, state_words: words,
    source: "agent", sightings: 1, task_id: "t-run", task_key: "FOR-13", reported_at: on("11-12"), ...fields,
  });

  it("lists the findings reported during the sprint, each with its state", async () => {
    const routes = sprintRoutes();
    routes[FINDINGS_URL] = { findings: [finding(41, "open", "open"), finding(40, "declined", "declined")] };
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    const region = await screen.findByRole("region", { name: /^Findings from this sprint/ });
    const items = within(region).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual(["Finding 41FOR-F41, S3, open", "Finding 40FOR-F40, S3, declined"]);
    expect(within(items[0]).getByRole("link", { name: "Finding 41" }).getAttribute("href")).toMatch(/findings.*FOR-F41/);
  });

  it("colours a finding that waits for a decision only where it is urgent", async () => {
    const routes = sprintRoutes();
    routes[FINDINGS_URL] = { findings: [finding(41, "open", "open", { severity: "S2" }), finding(40, "open", "open"), finding(39, "fixed", "fixed", { severity: "S1" })] };
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    const region = await screen.findByRole("region", { name: /^Findings from this sprint/ });
    const coloured = (words) => within(region).getByText(words).className;
    expect(coloured("S2, open")).toContain("tone-attention");
    expect(coloured("S3, open")).toContain("tone-idle");
    expect(coloured("S1, fixed")).toContain("tone-idle");
  });

  it("shows five findings, and the rest when asked", async () => {
    const routes = sprintRoutes();
    routes[FINDINGS_URL] = { findings: Array.from({ length: 7 }, (_, index) => finding(index + 1, "open", "open")) };
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    const region = await screen.findByRole("region", { name: /^Findings from this sprint/ });
    expect(within(region).getAllByRole("listitem")).toHaveLength(5);
    fireEvent.click(within(region).getByRole("button", { name: "Show all 7" }));
    expect(within(region).getAllByRole("listitem")).toHaveLength(7);
  });

  it("has no group for findings where none was reported", async () => {
    const { fetchImpl } = await renderSprint();
    await waitFor(() => expect(calls(fetchImpl, "GET", FINDINGS_URL.slice(4))).toHaveLength(1));
    await screen.findByRole("table", { name: "To do" });
    expect(screen.queryByRole("region", { name: /^Findings/ })).toBeNull();
    // Nor one for what needs the person where nothing does.
    expect(screen.queryByRole("region", { name: /^Needs you/ })).toBeNull();
  });
});

describe("a task a person finished by hand", () => {
  const handMerged = taskPayload("t-hand", "FOR-11", "done", {
    finished: { how: "merged_by_hand", by: "masis", at: "2026-11-12T16:30:00Z", sha: "b8c00978e2f86dec", reason: "Reviewed by hand." },
  });
  const closed = taskPayload("t-closed", "FOR-12", "done", {
    finished: { how: "closed_by_hand", by: "ana", at: "2026-11-12T16:30:00Z", sha: null, reason: "Done elsewhere." },
  });
  const routes = () => sprintRoutes({ tasks: [...TASKS, handMerged, closed] });

  it("says how and by whom beside its title, with the reason on hover", async () => {
    await renderSprint("/dashboard/sprints/sprint-56", routes());
    const merged = within(screen.getByText("FOR-11").closest("tr")).getByText("merged by hand by masis");
    expect(merged).toHaveAttribute("title", "Merged by hand by masis on 12 Nov as b8c0097. Reviewed by hand.");
    const closedRow = within(screen.getByText("FOR-12").closest("tr")).getByText("closed by hand by ana");
    expect(closedRow).toHaveAttribute("title", "Closed by hand by ana on 12 Nov, not checked by Foreman. Done elsewhere.");
    // Of one Foreman merged there is nothing to say.
    expect(screen.getByText("FOR-10").closest("tr")).not.toHaveTextContent(/by hand/);
  });

  it("names the person on its card on the board", async () => {
    window.localStorage.clear();
    await renderSprint("/dashboard/sprints/sprint-56/board", routes());
    const done = await screen.findByRole("region", { name: "Done" });
    expect(within(done).getByText("Merged by hand by masis").closest("[title]")).toHaveAttribute("title", "Merged by hand by masis on 12 Nov as b8c0097.");
    expect(within(done).getByText("Closed by hand by ana")).toBeInTheDocument();
    expect(within(screen.getByText("FOR-10").closest("article")).queryByText(/by hand/)).toBeNull();
  });
});

describe("a task whose step waits for a resource", () => {
  const asked = new Date();
  asked.setHours(14, 6, 0, 0);
  const waits = (item) => ({ step: "test", asked_at: asked.toISOString(), needs: [item.name], waits_for: [item], words: "" });
  const staging = waits({ name: "Staging environment", place: "server", held_by: ["FOR-258"], cap: null });
  const task = (waits_for_resources, fields = {}) =>
    taskPayload("t-wait", "FOR-13", "in_progress", { workflow_current_step: "test", waits_for_resources, ...fields });

  it("says after which task beside its step in the list", async () => {
    await renderSprint("/dashboard/sprints/sprint-56", sprintRoutes({ tasks: [task(staging)] }));
    expect(rowCells("FOR-13")[0]).toBe("Waiting");
    expect(rowCells("FOR-13")[2]).toBe("Title of FOR-13Test, after FOR-258, which has Staging environment");
  });

  it("says it on its card", async () => {
    window.localStorage.clear();
    await renderSprint("/dashboard/sprints/sprint-56/board", sprintRoutes({ tasks: [task(staging)] }));
    const card = (await screen.findByText("FOR-13")).closest("article");
    expect(card).toHaveTextContent("After FOR-258, which has Staging environment");
  });

  it("says it no more once the step runs", async () => {
    await renderSprint("/dashboard/sprints/sprint-56", sprintRoutes({ tasks: [task(staging, { step_running: true, running: { started_at: asked.toISOString(), worker: null, worker_seen_at: null, queued: null, last: null } })] }));
    expect(screen.getByText("Running")).toBeInTheDocument();
    expect(screen.queryByText(/which has/)).toBeNull();
  });
});

describe("the board", () => {
  beforeEach(() => window.localStorage.clear());

  async function renderBoard(routes) {
    return renderSprint("/dashboard/sprints/sprint-56/board", routes);
  }
  const columnNames = () => screen.getAllByRole("region").map((region) => region.getAttribute("aria-label")).filter(Boolean);

  it("has To do first, one column per workflow step, and Done last", async () => {
    await renderBoard();
    expect(await screen.findByRole("region", { name: "To do" })).toBeInTheDocument();
    expect(columnNames()).toEqual(["Tasks", "To do", "Develop", "Test", "Review", "Merge approval", "Merge", "Done"]);
  });

  it("builds its columns from the project's workflow, not from names in the page", async () => {
    const other = {
      id: "research",
      name: "Research",
      steps: [
        { id: "gather", role: "researcher", policy: null },
        { id: "write_up", role: "writer", policy: null },
        { id: "finish", role: "_builtin:mark_done", policy: null },
      ],
    };
    await renderBoard(sprintRoutes({ workflow: other, tasks: [taskPayload("t1", "FOR-1", "in_progress", { workflow_current_step: "write_up" })] }));
    await screen.findByRole("region", { name: "Gather" });
    expect(columnNames()).toEqual(["Tasks", "To do", "Gather", "Write up", "Done"]);
    expect(within(screen.getByRole("region", { name: "Write up" })).getByText("FOR-1")).toBeInTheDocument();
  });

  it("puts each task in its column with a count, and folds an empty one to a strip with its name", async () => {
    await renderBoard();
    const queued = await screen.findByRole("region", { name: "To do" });
    expect(within(queued).getByText("2")).toBeInTheDocument();
    expect(within(queued).getByText("FOR-17")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Test" })).getByText("FOR-13")).toBeInTheDocument();
    const merge = screen.getByRole("region", { name: "Merge approval" });
    expect(within(merge).getByText("FOR-14")).toBeInTheDocument();
    expect(within(merge).getByText("tests").parentElement).toHaveTextContent(/^testsreviewb232eb1$/);
    expect(within(screen.getByRole("region", { name: "Done" })).getByText("FOR-10")).toBeInTheDocument();
    const develop = screen.getByRole("region", { name: "Develop" });
    expect(within(develop).getByRole("button", { name: "Show Develop" })).toHaveAttribute("aria-expanded", "false");
    expect(develop).not.toHaveTextContent("0");
  });

  it("has the latest done task first", async () => {
    const done = (id, day) => taskPayload(id, `FOR-${day}`, "done", { finished: { how: "merged", by: null, at: new Date(2025, 0, day, 12, 0).toISOString(), sha: null } });
    await renderBoard(sprintRoutes({ tasks: [done("t7", 7), done("t9", 9), done("t8", 8)] }));
    const column = await screen.findByRole("region", { name: "Done" });
    expect(within(column).getAllByRole("link").map((link) => link.textContent)).toEqual(["Title of FOR-9", "Title of FOR-8", "Title of FOR-7"]);
  });

  it("folds and opens a column, and remembers the choice for the project", async () => {
    await renderBoard();
    const queued = await screen.findByRole("region", { name: "To do" });
    fireEvent.click(within(queued).getByRole("button", { name: "Fold To do" }));
    const folded = screen.getByRole("region", { name: "To do" });
    expect(within(folded).queryByText("FOR-17")).toBeNull();
    expect(folded).toHaveTextContent("2");
    expect(JSON.parse(window.localStorage.getItem("foreman.dashboard.board.folded.foreman"))).toEqual({ queued: true });

    // An empty column opens on request, and stays open while it is empty.
    fireEvent.click(screen.getByRole("button", { name: "Show Develop" }));
    expect(within(screen.getByRole("region", { name: "Develop" })).getByRole("button", { name: "Fold Develop" })).toBeInTheDocument();
    fireEvent.click(within(folded).getByRole("button", { name: "Show To do" }));
    expect(within(screen.getByRole("region", { name: "To do" })).getByText("FOR-17")).toBeInTheDocument();
  });

  it("shows on a folded column that a task in it needs you", async () => {
    window.localStorage.setItem("foreman.dashboard.board.folded.foreman", JSON.stringify({ "step:merge_approval": true }));
    await renderBoard();
    const merge = await screen.findByRole("region", { name: "Merge approval" });
    expect(within(merge).queryByText("FOR-14")).toBeNull();
    expect(merge.querySelector(".waiting")).toHaveTextContent("1");
  });

  it("approves from a card and reloads", async () => {
    const routes = sprintRoutes();
    routes["POST /api/v1/tasks/t-merge/approve"] = { ok: true };
    const { fetchImpl } = await renderBoard(routes);
    const merge = await screen.findByRole("region", { name: "Merge approval" });
    expect(screen.getAllByRole("button", { name: /^Approve/ })).toHaveLength(1);
    fireEvent.click(within(merge).getByRole("button", { name: "Approve FOR-14" }));
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Approved FOR-14."));
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/t-merge/approve")[0].body).toEqual({ version: "b232eb1aa0c0ffee" });
  });

  it("fits in the window: a long column scrolls its cards under its heading", async () => {
    await renderBoard();
    await screen.findByRole("region", { name: "To do" });
    // The board sets its height limit from where it starts in the window.
    expect(document.querySelector(".board-frame").style.getPropertyValue("--board-height")).toMatch(/px$/);
    const css = readFileSync(join(process.cwd(), "src", "styles", "sprint.css"), "utf8");
    const rule = (selector) => css.match(new RegExp(`\\n${selector.replace(/[.-]/g, "\\$&")} \\{([^}]*)\\}`))?.[1] ?? "";
    expect(rule(".board__cards")).toContain("max-height: calc(var(--board-height) - var(--band-height))");
    expect(rule(".board__cards")).toContain("overflow-y: auto");
    expect(rule(".board")).toContain("overflow-y: hidden");
  });

  it("says on a card what its task does, where the column does not", async () => {
    await renderBoard(
      sprintRoutes({
        tasks: [
          taskPayload("t1", "FOR-1", "in_progress", { workflow_current_step: "develop", step_running: true }),
          taskPayload("t2", "FOR-2", "todo", { waits_for: ["FOR-1"] }),
          taskPayload("t3", "FOR-3", "todo"),
          TASKS[0],
        ],
      }),
    );
    const card = async (key) => within((await screen.findByText(`Title of ${key}`)).closest("article"));
    expect((await card("FOR-1")).getByText("Running")).toHaveClass("status__word");
    expect((await screen.findByText("Title of FOR-2")).closest("article")).toHaveTextContent(/After FOR-1$/);
    expect((await screen.findByText("Title of FOR-3")).closest("article").textContent).toBe("FOR-3Title of FOR-3");
  });

  it("has nothing to drag", async () => {
    await renderBoard();
    await screen.findByRole("region", { name: "To do" });
    expect(document.querySelector("[draggable]")).toBeNull();
  });
});

describe("edit and the state action", () => {
  it("edits the title and goal through the sprint endpoint", async () => {
    const routes = sprintRoutes();
    routes["PATCH /api/v1/sprints/sprint-56"] = { id: "sprint-56" };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    await openEdit();
    const dialog = screen.getByRole("dialog", { name: "Edit sprint" });
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Sprint 56: honest engine" } });
    fireEvent.change(within(dialog).getByLabelText("Goal (optional)"), { target: { value: "New goal." } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(calls(fetchImpl, "PATCH", "/api/v1/sprints/sprint-56")[0].body).toEqual({ title: "Sprint 56: honest engine", goal: "New goal." }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("shows a refusal to an edit inside the dialog", async () => {
    const routes = sprintRoutes();
    routes["PATCH /api/v1/sprints/sprint-56"] = reply(422, { error: "Sprint title cannot be empty.", code: "invalid_request" });
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    await openEdit();
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Changed title" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Sprint title cannot be empty.");
  });

  it("finishes an active sprint after confirmation", async () => {
    const routes = sprintRoutes({ sprint: sprintPayload({ ready_to_finish: true }) });
    routes["PATCH /api/v1/sprints/sprint-56"] = { id: "sprint-56", status: "completed" };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    expect(screen.queryByRole("button", { name: "Start sprint" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Finish sprint" }));
    const dialog = screen.getByRole("dialog", { name: "Finish this sprint" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Finish sprint" }));
    await waitFor(() => expect(calls(fetchImpl, "PATCH", "/api/v1/sprints/sprint-56")[0].body).toEqual({ status: "completed" }));
  });

  it("has Finish sprint under More while tasks are left, and shows the API's sentence when it is refused", async () => {
    const routes = sprintRoutes();
    routes["PATCH /api/v1/sprints/sprint-56"] = reply(422, {
      error: "Sprint cannot be completed while unresolved tasks remain: FOR-14. Finish or cancel them, or cancel the sprint.",
      code: "invalid_request",
    });
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    expect(topBar().queryByRole("button", { name: "Finish sprint" })).toBeNull();
    fireEvent.click(topBar().getByRole("button", { name: "More" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Finish sprint" }));
    const dialog = screen.getByRole("dialog", { name: "Finish this sprint" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Finish sprint" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Sprint cannot be completed while unresolved tasks remain: FOR-14.");
  });

  it("starts a planned sprint and offers no Finish", async () => {
    const routes = sprintRoutes({ sprint: sprintPayload({ status: "planned", started_at: null }) });
    routes["PATCH /api/v1/sprints/sprint-56"] = { id: "sprint-56", status: "active" };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    expect(topBar().getByRole("button", { name: "Planned" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Finish sprint" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Start sprint" }));
    await waitFor(() => expect(calls(fetchImpl, "PATCH", "/api/v1/sprints/sprint-56")[0].body).toEqual({ status: "active" }));
  });

  it("offers to reopen a finished sprint, and no Add from backlog", async () => {
    await renderSprint(
      "/dashboard/sprints/sprint-56",
      sprintRoutes({ sprint: sprintPayload({ status: "completed", completed_at: "2025-01-02T10:00:00Z" }) }),
    );
    expect(screen.getAllByRole("button", { name: /sprint$/ }).map((button) => button.textContent)).toEqual(["Reopen sprint"]);
    expect(screen.queryByRole("button", { name: "Add from backlog" })).toBeNull();
    expect(topBar().getByRole("button", { name: "Finished" })).toHaveAttribute("title", "Finished 2 Jan 2025");
  });
});

describe("an active sprint whose every task is finished", () => {
  it("says at the top that it is ready to finish, with Finish sprint beside it", async () => {
    await renderSprint("/dashboard/sprints/sprint-56", sprintRoutes({ sprint: sprintPayload({ ready_to_finish: true }) }));
    expect(topBar().getByText("Ready to finish")).toBeInTheDocument();
    expect(topBar().getByRole("button", { name: "Finish sprint" })).toBeInTheDocument();
  });
});

describe("a finished sprint's checkpoint", () => {
  const finished = (checkpoint) =>
    sprintRoutes({ sprint: sprintPayload({ status: "completed", completed_at: "2025-01-02T10:00:00Z", checkpoint }) });
  const stateRow = () => within(screen.getByRole("region", { name: "Sprint" })).getByText("State").closest(".details-list__row");

  it("says in State which commit the sprint's tag marks, and the tag on hover", async () => {
    await renderSprint(
      "/dashboard/sprints/sprint-56",
      finished({ tag: "checkpoint-20250102-engine-truthfulness", sha: "6332732aa0c0ffee", note_path: "docs/checkpoints/checkpoint-20250102-engine-truthfulness.md", problem: null }),
    );
    expect(stateRow()).toHaveTextContent(/State\s*Finished 2 Jan 2025 at 6332732$/);
    expect(within(stateRow()).getByTitle("Tagged checkpoint-20250102-engine-truthfulness")).toBeInTheDocument();
    // Neither the tag's name nor the note's path is a row of its own.
    const details = screen.getByRole("region", { name: "Sprint" });
    expect(details).not.toHaveTextContent("checkpoint-20250102");
    expect(details).not.toHaveTextContent("docs/checkpoints");
    // The top bar has the word, and the rest on hover.
    expect(topBar().getByRole("button", { name: "Finished" })).toHaveAttribute(
      "title",
      "Finished 2 Jan 2025 at 6332732, tagged checkpoint-20250102-engine-truthfulness",
    );
  });

  it("says when a finished sprint was not tagged, and why on hover", async () => {
    await renderSprint("/dashboard/sprints/sprint-56", finished({ tag: null, sha: null, note_path: null, problem: "The repository has no branch 'main' to tag." }));
    expect(stateRow()).toHaveTextContent(/State\s*Finished 2 Jan 2025, not tagged$/);
    expect(within(stateRow()).getByTitle("The repository has no branch 'main' to tag.")).toBeInTheDocument();
    expect(topBar().getByRole("button", { name: "Finished" })).toHaveAttribute(
      "title",
      "Finished 2 Jan 2025, not tagged: The repository has no branch 'main' to tag.",
    );
  });

  it("says nothing about a tag on a sprint finished before sprints were tagged", async () => {
    await renderSprint("/dashboard/sprints/sprint-56", finished(null));
    expect(stateRow()).toHaveTextContent(/State\s*Finished 2 Jan 2025$/);
  });
});

describe("new task in the sprint", () => {
  it("writes a task straight into this sprint and reloads", async () => {
    const routes = sprintRoutes();
    routes["POST /api/v1/sprints/sprint-56/tasks"] = { id: "task-new", task_key: "FOR-99", title: "Tighten the retry" };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    expect(dialog).not.toHaveAccessibleDescription();
    fireEvent.change(within(dialog).getByLabelText(/Title/), { target: { value: "Tighten the retry" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^(Create|File|Add)/ }));
    await waitFor(() =>
      expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/tasks")[0].body).toMatchObject({
        title: "Tighten the retry",
      }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("status")).toHaveTextContent("FOR-99 added to Sprint 56: engine truthfulness.");
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog")).toHaveLength(0);
  });

  it("can make the new task wait for unfinished tasks of the sprint", async () => {
    const routes = sprintRoutes();
    routes["POST /api/v1/sprints/sprint-56/tasks"] = { id: "task-new", task_key: "FOR-99", title: "Tighten the retry" };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    const open = TASKS.filter((task) => ["todo", "in_progress", "blocked"].includes(task.status));
    const finished = TASKS.find((task) => task.status === "done");
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    fireEvent.change(within(dialog).getByLabelText(/Title/), { target: { value: "Tighten the retry" } });
    fireEvent.click(await within(dialog).findByRole("button", { name: "Make it wait for other tasks" }));
    // A finished task is nothing to wait for.
    expect(within(dialog).getAllByRole("checkbox")).toHaveLength(open.length);
    if (finished) expect(within(dialog).queryByRole("checkbox", { name: new RegExp(finished.title) })).toBeNull();
    fireEvent.click(within(dialog).getAllByRole("checkbox")[0]);
    expect(within(dialog).getByRole("button", { name: "Waits for 1 task" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Add task" }));
    await waitFor(() =>
      expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/tasks")[0].body).toMatchObject({
        title: "Tighten the retry",
        depends_on: [open[0].id],
      }),
    );
  });

  it("is not offered on a finished sprint", async () => {
    const routes = sprintRoutes();
    routes[SPRINT_URL] = sprintPayload({ status: "completed", completed_at: "2026-11-11T10:00:00Z" });
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    expect(screen.queryByRole("button", { name: "New task" })).toBeNull();
  });
});

describe("add from backlog", () => {
  const accepted = [
    backlogTask("task-a", "Resume a stale agent step in place", "accepted", { task_key: "FOR-81" }),
    backlogTask("task-b", "Check the lease fencing token", "accepted", { task_key: "FOR-82" }),
  ];
  const withAccepted = () => {
    const routes = sprintRoutes();
    routes[ACCEPTED_URL] = { tasks: accepted, total: 2, counts: { accepted: 2 }, triage: "human" };
    return routes;
  };

  it("lists accepted work and plans the chosen tasks into this sprint", async () => {
    const routes = withAccepted();
    routes["POST /api/v1/projects/foreman/backlog/plan"] = { planned: 1 };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    fireEvent.click(screen.getByRole("button", { name: "Add from backlog" }));
    const dialog = await screen.findByRole("dialog", { name: "Add from backlog" });
    expect(dialog).toHaveClass("dialog--wide");
    expect(await within(dialog).findByText("Resume a stale agent step in place")).toBeInTheDocument();
    expect(within(dialog).getByText("FOR-81")).toBeInTheDocument();
    expect(within(dialog).getByText("FOR-82")).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "Plan" })).toBeDisabled();
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Check the lease fencing token/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Plan 1 task" }));
    await waitFor(() =>
      expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog/plan")[0].body).toEqual({
        task_ids: ["task-b"],
        sprint_id: "sprint-56",
      }),
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.getByRole("status")).toHaveTextContent("1 task planned into Sprint 56: engine truthfulness.");
  });

  it("filters by key or title, pages inside the list without jumping height, and keeps selections", async () => {
    const page2 = [backlogTask("task-c", "Follow-up task on page two", "accepted", { task_key: "FOR-83" })];
    const routes = sprintRoutes();
    routes[ACCEPTED_URL] = { tasks: accepted, total: 3, counts: { accepted: 3 }, triage: "human" };
    routes["GET /api/v1/projects/foreman/backlog?limit=100&offset=2"] = {
      tasks: page2,
      total: 3,
      counts: { accepted: 3 },
      triage: "human",
    };
    routes["GET /api/v1/projects/foreman/backlog?q=FOR-82&limit=100&offset=0"] = {
      tasks: [accepted[1]],
      total: 1,
      counts: { accepted: 3 },
      triage: "human",
    };
    routes["POST /api/v1/projects/foreman/backlog/plan"] = { planned: 2 };

    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    fireEvent.click(screen.getByRole("button", { name: "Add from backlog" }));
    const dialog = await screen.findByRole("dialog", { name: "Add from backlog" });
    const list = await within(dialog).findByRole("list");
    expect(within(dialog).getByText("3 tasks")).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: /Show fewer/ })).toBeNull();

    // Select a task on page 1, load page 2 via the in-list Load more row, confirm selection survives.
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Resume a stale/ }));
    expect(within(dialog).getByText("1 selected, 3 tasks")).toBeInTheDocument();
    fireEvent.click(within(list).getByRole("button", { name: "Load more (1 remaining)" }));
    expect(await within(dialog).findByText("FOR-83")).toBeInTheDocument();
    expect(within(dialog).getByText("1 selected, 3 tasks")).toBeInTheDocument();
    expect(within(dialog).queryByRole("button", { name: /Show fewer/ })).toBeNull();

    // Filter the list by key, select another task, and verify both selected IDs submit cleanly.
    fireEvent.change(within(dialog).getByLabelText("Filter the backlog"), { target: { value: "FOR-82" } });
    await waitFor(() =>
      expect(
        fetchImpl.calls.some((entry) => entry.method === "GET" && entry.url.includes("q=FOR-82")),
      ).toBe(true),
    );
    expect(await within(dialog).findByText("FOR-82")).toBeInTheDocument();
    expect(within(dialog).getByText("1 selected, 1 match")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("checkbox", { name: /Check the lease fencing token/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Plan 2 tasks" }));
    await waitFor(() =>
      expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog/plan")[0].body).toEqual({
        task_ids: ["task-a", "task-b"],
        sprint_id: "sprint-56",
      }),
    );
  });

  it("shows the API's sentence when planning is refused, and keeps the dialog open", async () => {
    const routes = withAccepted();
    routes["POST /api/v1/projects/foreman/backlog/plan"] = reply(422, { error: "Sprint is completed; plan into an open sprint.", code: "invalid_request" });
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    fireEvent.click(screen.getByRole("button", { name: "Add from backlog" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(await within(dialog).findByRole("checkbox", { name: /Resume a stale/ }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Plan 1 task" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Sprint is completed; plan into an open sprint.");
  });

  it("says so when no accepted work is waiting", async () => {
    await renderSprint();
    fireEvent.click(screen.getByRole("button", { name: "Add from backlog" }));
    expect(await screen.findByText(/Nothing is waiting to be planned/)).toBeInTheDocument();
  });
});

describe("the tabs", () => {
  it("are Tasks, with its count and its controls on the tab line, and Activity, whose filters are in its list", async () => {
    await renderSprint();
    const tabs = screen.getByRole("navigation", { name: "Sprint" });
    expect(within(tabs).getByRole("link", { name: /^Tasks/ })).toHaveTextContent("Tasks 5");
    const line = tabs.parentElement;
    expect(within(line).getByRole("button", { name: "Add from backlog" })).toBeInTheDocument();
    expect(within(line).getByRole("button", { name: "View: List" })).toBeInTheDocument();

    fireEvent.click(within(tabs).getByRole("link", { name: "Activity" }));
    expect(await screen.findByText("Nothing has happened to this sprint's tasks yet.")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/dashboard/sprints/sprint-56/activity");
    const activityLine = screen.getByRole("navigation", { name: "Sprint" }).parentElement;
    const filters = within(screen.getByRole("region", { name: "Activity" })).getByRole("search", { name: "Filter activity" });
    expect(within(filters).getByLabelText("By")).toBeInTheDocument();
    expect(within(filters).getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");
    expect(within(filters).getByRole("button", { name: "Problems" })).toHaveAttribute("aria-pressed", "false");
    expect(within(activityLine).queryByRole("button", { name: "Problems" })).toBeNull();
    expect(within(activityLine).queryByRole("button", { name: "Add from backlog" })).toBeNull();
    expect(screen.queryByRole("table", { name: "To do" })).toBeNull();
    // The head stays.
    expect(screen.getByRole("group", { name: "Goal" })).toBeInTheDocument();
  });
});

describe("the sprint page on a phone", () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each(["/dashboard/sprints/sprint-56", "/dashboard/sprints/sprint-56?tab=details"])("has the details under the list at %s", async (address) => {
    stubWidth(390);
    await renderSprint(address);
    const list = await screen.findByRole("table", { name: "To do" });
    const details = await screen.findByRole("region", { name: "Sprint" });
    expect(within(details).getByText("Spend")).toBeInTheDocument();
    expect(list.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(screen.getByRole("navigation", { name: "Sprint" })).getAllByRole("link")).toHaveLength(3);
    // Nothing waits for a person, so nothing stands over the list.
    expect(screen.queryByRole("region", { name: /^Needs you/ })).toBeNull();
  });
});

describe("activity", () => {
  const ACTIVITY = "/dashboard/sprints/sprint-56/activity";
  const page = (items, total = items.length, offset = 0) => ({ items, total, limit: 25, offset });
  const cells = (row) => within(row).getAllByRole("cell").map((cell) => cell.textContent);

  it("is one line per row: when, the task, what happened naming its step, who, how long, what it cost", async () => {
    const runs = [
      sprintRun("run-9", "t-merge", "review", {
        role_id: "code_reviewer",
        outcome: "steer",
        outcome_detail: "The log can still contain the host and port.",
      }),
      sprintRun("run-8", "t-merge", "test", { role_id: "_builtin:run_tests", backend: "builtin", model: null, outcome: "success", cost_usd: 0 }),
      sprintRun("run-7", "t-merge", "develop", { duration_ms: 261900 }),
      sprintRun("run-6", "t-merge", "merge", { role_id: "_builtin:merge", backend: "builtin", model: null, outcome: "success", duration_ms: 100, cost_usd: 0 }),
      sprintRun("ev-1", "t-run", null, { source: "event", outcome: "cancelled", actor: "ana", outcome_detail: "Not needed.", duration_ms: null, cost_usd: 0 }),
    ];
    await renderSprint(ACTIVITY, sprintRoutes({ runs }));
    const table = await screen.findByRole("table", { name: /^Activity/ });
    expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual([
      "When",
      "Key",
      "What happened",
      "Took and spent",
      "By",
    ]);
    const rows = within(table).getAllByRole("row").slice(1);
    expect(cells(rows[0]).slice(1)).toEqual([
      "FOR-14",
      "Sent back: The log can still contain the host and port. Title of FOR-14",
      "7 s, $0.12",
      "Code reviewer",
    ]);
    // By names the role; the model is on hover.
    expect(within(rows[0]).getByText("Code reviewer")).toHaveAttribute("title", "sonnet-5-5");
    expect(cells(rows[1]).slice(2)).toEqual(["Tests passed Title of FOR-14", "7 s", "Foreman"]);
    expect(cells(rows[2]).slice(2)).toEqual(["Developed Title of FOR-14", "4 min, $0.12", "Developer"]);
    // A step that took under a second says nothing about it.
    expect(cells(rows[3]).slice(2)).toEqual(["Merged Title of FOR-14", "Foreman"]);
    expect(cells(rows[4]).slice(2)).toEqual(["Cancelled: Not needed. Title of FOR-13", "ana"]);
    expect(screen.queryByRole("button", { name: "Earlier" })).toBeNull();
  });

  it("says Merged as only of a merge that succeeded, though every run names the commit it ran on", async () => {
    const head = "12ac73a".padEnd(40, "0");
    const landed = "c4002b8".padEnd(40, "0");
    const run = (id, step, fields) => sprintRun(id, "t-merge", step, { commit_sha: head, merged_sha: null, ...fields });
    const engine = (role) => ({ role_id: `_builtin:${role}`, backend: "builtin", model: null, cost_usd: 0 });
    const problems = [
      run("r7", "merge", { ...engine("merge"), outcome: "conflict", outcome_detail: "CONFLICT in ui.css. Aborted." }),
      run("r5", "review", { role_id: "code_reviewer", outcome: "steer", outcome_detail: "A row reads as merged." }),
      run("r3", "test", { ...engine("run_tests"), outcome: "failure", outcome_detail: "2 tests failed." }),
    ];
    const runs = [
      run("r9", "merge", { ...engine("merge"), backend: "human", actor: "ada", outcome: "success", merged_sha: landed }),
      run("r8", "merge", { ...engine("merge"), outcome: "success", outcome_detail: "Merge made by git.", merged_sha: landed }),
      run("r8b", "merge", { ...engine("merge"), outcome: "success", outcome_detail: "Merge made by git." }),
      problems[0],
      run("r6", "review", { role_id: "code_reviewer", outcome: "approve" }),
      problems[1],
      run("r4", "test", { ...engine("run_tests"), outcome: "success" }),
      problems[2],
      run("r2", "develop", {}),
    ];
    const routes = sprintRoutes({ runs });
    routes[PROBLEM_STEPS_URL] = page(problems);
    await renderSprint(ACTIVITY, routes);
    const said = () => within(screen.getByRole("table", { name: /^Activity/ })).getAllByRole("row").slice(1)
      .map((row) => cells(row)[2].replace(" Title of FOR-14", ""));
    await screen.findByText("Developed");
    const stopped = ["Merge conflict: CONFLICT in ui.css.", "Sent back: A row reads as merged.", "Tests failed: 2 tests failed."];
    expect(said()).toEqual([
      "Merged by hand as c4002b8", "Merged as c4002b8", "Merged",
      stopped[0], "Approved", stopped[1], "Tests passed", stopped[2], "Developed",
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Problems" }));
    await waitFor(() => expect(said()).toEqual(stopped));
  });

  it("groups its rows by day, each under its name with the time alone", async () => {
    const at = (day, hour) => new Date(2025, 0, day, hour, 5).toISOString();
    const runs = [sprintRun("a", "t-merge", "develop", { at: at(8, 12) }), sprintRun("b", "t-merge", "develop", { at: at(8, 9) }), sprintRun("c", "t-run", "develop", { at: at(7, 23) })];
    await renderSprint(ACTIVITY, sprintRoutes({ runs }));
    const first = await screen.findByRole("region", { name: "Wednesday 8 January 2025" });
    const second = screen.getByRole("region", { name: "Tuesday 7 January 2025" });
    const times = (region) => within(region).getAllByRole("row").slice(1).map((row) => cells(row)[0]);
    expect(times(first)).toEqual(["12:05", "09:05"]);
    expect(times(second)).toEqual(["23:05"]);
    expect(within(second).getByText("23:05")).toHaveAttribute("title", "7 Jan 2025, 23:05");
    expect(first.querySelector("thead")).toHaveClass("visually-hidden");
    expect(second.querySelector("thead")).toHaveClass("visually-hidden");
  });

  it("leads a run's row to that run on the task's Activity, and a user's act to the task", async () => {
    const runs = [
      sprintRun("run-9", "t-merge", "develop"),
      sprintRun("ev-1", "t-run", null, { source: "event", outcome: "closed", actor: "ana" }),
    ];
    await renderSprint(ACTIVITY, sprintRoutes({ runs }));
    const rows = within(await screen.findByRole("table", { name: /^Activity/ })).getAllByRole("row").slice(1);
    expect(within(rows[0]).getByRole("link")).toHaveAttribute("href", "/dashboard/tasks/t-merge/activity?run=run-9");
    expect(within(rows[1]).getByRole("link")).toHaveAttribute("href", "/dashboard/tasks/t-run");
    // Anywhere on the row goes there, not only its link.
    fireEvent.click(within(rows[0]).getByText("Developed"));
    expect(window.location.pathname).toBe("/dashboard/tasks/t-merge/activity");
    expect(window.location.search).toBe("?run=run-9");
  });

  it("shows only problems when asked, and says when there were none", async () => {
    const routes = sprintRoutes({ runs: [sprintRun("run-9", "t-merge", "review")] });
    routes[PROBLEM_STEPS_URL] = page([]);
    const { fetchImpl } = await renderSprint(ACTIVITY, routes);
    await screen.findByRole("table", { name: /^Activity/ });
    fireEvent.click(screen.getByRole("button", { name: "Problems" }));
    expect(await screen.findByText("Nothing was sent back, failed or was blocked in this sprint.")).toBeInTheDocument();
    expect(calls(fetchImpl, "GET", PROBLEM_STEPS_URL.slice(4))).toHaveLength(1);
  });

  it("loads earlier rows 25 at a time, and goes back with Show fewer", async () => {
    const many = (prefix, count) => Array.from({ length: count }, (_, index) => sprintRun(`${prefix}${index}`, "t-merge", "test"));
    const routes = sprintRoutes();
    routes[STEPS_URL] = page(many("a", 25), 29);
    routes["GET /api/v1/sprints/sprint-56/activity?limit=25&offset=25"] = page(many("b", 4), 29, 25);
    await renderSprint(ACTIVITY, routes);
    const rowCount = () => within(screen.getByRole("table", { name: /^Activity/ })).getAllByRole("row").length - 1;
    await waitFor(() => expect(rowCount()).toBe(25));
    fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
    await waitFor(() => expect(rowCount()).toBe(29));
    expect(screen.queryByRole("button", { name: "Earlier" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(rowCount()).toBe(25);
  });

  it("keeps what one role, Foreman or users did, offering who appears in the sprint", async () => {
    const routes = sprintRoutes({ runs: [sprintRun("run-9", "t-merge", "review", { role_id: "code_reviewer" })] });
    routes[STEPS_URL].who = ["code_reviewer", "developer", "foreman", "user"];
    routes["GET /api/v1/sprints/sprint-56/activity?by=developer&limit=25&offset=0"] = page([sprintRun("run-7", "t-merge", "develop")]);
    routes["GET /api/v1/sprints/sprint-56/activity?only=problems&by=developer&limit=25&offset=0"] = page([]);
    await renderSprint(ACTIVITY, routes);
    await screen.findByRole("table", { name: /^Activity/ });
    const by = screen.getByLabelText("By");
    expect(within(by).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "Everybody",
      "Code reviewer",
      "Developer",
      "Foreman",
      "Users",
    ]);
    fireEvent.change(by, { target: { value: "developer" } });
    expect(await screen.findByText("Developed")).toBeInTheDocument();
    expect(screen.queryByText("Sent back")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Problems" }));
    expect(await screen.findByText("Nothing in this sprint matches these filters.")).toBeInTheDocument();
  });

  it("says when nothing has happened yet", async () => {
    await renderSprint(ACTIVITY);
    expect(await screen.findByText("Nothing has happened to this sprint's tasks yet.")).toBeInTheDocument();
  });
});

describe("when the sprint cannot be read", () => {
  it("shows the API's sentence and a way out", async () => {
    const fetchImpl = createFakeFetch({ ...sprintRoutes(), [SPRINT_URL]: reply(404, { error: "Sprint not found: sprint-56", code: "not_found" }) });
    renderApp("/dashboard/sprints/sprint-56", fetchImpl);
    expect(await screen.findByText("This sprint could not be shown")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Sprint not found: sprint-56");
  });
});

describe("the sprint's own holds (ADR-0043)", () => {
  it("shows its work in the top bar, with Pause there and Stop under More", async () => {
    const routes = sprintRoutes({
      sprint: sprintPayload({ work: work("working", { task_key: "FOR-13", step: "test", unfinished: 4, step_running: true }) }),
    });
    routes["POST /api/v1/sprints/sprint-56/pause"] = { task_keys: ["FOR-13"] };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    expect(topBar().getByRole("button", { name: "Working" })).toHaveAttribute("title", "FOR-13 Test");
    expect(topBar().queryByRole("button", { name: "Stop" })).toBeNull();
    fireEvent.click(topBar().getByRole("button", { name: "Pause" }));
    expect(await screen.findByText("Paused FOR-13.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/pause")).toHaveLength(1);
    routes["POST /api/v1/sprints/sprint-56/stop"] = { task_keys: ["FOR-13"] };
    fireEvent.click(topBar().getByRole("button", { name: "More" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Stop" }));
    expect(await screen.findByText("Stopped FOR-13.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/stop")).toHaveLength(1);
  });

  it("offers Resume when everything is paused", async () => {
    await renderSprint("/dashboard/sprints/sprint-56", sprintRoutes({ sprint: sprintPayload({ work: work("paused", { paused: 3, unfinished: 3 }) }) }));
    expect(topBar().getByRole("button", { name: "Resume" })).toBeInTheDocument();
    expect(topBar().queryByRole("button", { name: "Pause" })).toBeNull();
    expect(topBar().queryByRole("button", { name: "Start worker" })).toBeNull();
  });

  it("starts a worker when none runs, and says over the page why it could not", async () => {
    const routes = sprintRoutes({ sprint: sprintPayload({ work: work("waiting", { unfinished: 2, no_worker: true }) }) });
    routes["POST /api/v1/projects/foreman/agent/start"] = reply(409, { error: "Another engine holds the lock.", code: "conflict" });
    await renderSprint("/dashboard/sprints/sprint-56", routes);
    expect(topBar().getByRole("button", { name: "No worker" })).toBeInTheDocument();
    fireEvent.click(topBar().getByRole("button", { name: "More" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Start worker" }));
    expect(await within(screen.getByRole("main")).findByRole("alert")).toHaveTextContent("Another engine holds the lock.");
  });

  it("is blocked from More, with a reason, and unblocked beside its title", async () => {
    const routes = sprintRoutes({ sprint: sprintPayload({ work: work("waiting", { unfinished: 4 }) }) });
    routes["POST /api/v1/sprints/sprint-56/block"] = { block: { reason: "design review" } };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Block sprint" }));
    const dialog = screen.getByRole("dialog", { name: "Block this sprint" });
    expect(dialog).toHaveTextContent("the next sprint does not start");
    fireEvent.change(within(dialog).getByLabelText("Why it is blocked"), { target: { value: "design review" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Block sprint" }));
    await waitFor(() => expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/block")[0].body).toEqual({ reason: "design review" }));

    const blocked = sprintRoutes({
      sprint: sprintPayload({
        block: { scope: "sprint", reason: "design review", by: "ana", at: "2026-11-02T14:02:00Z" },
        work: work("blocked", { scope: "sprint", reason: "design review", by: "ana", at: "2026-11-02T14:02:00Z", unfinished: 4 }),
      }),
    });
    blocked["POST /api/v1/sprints/sprint-56/unblock"] = { unblocked: { reason: "design review" } };
    cleanupApp();
    const second = await renderSprint("/dashboard/sprints/sprint-56", blocked);
    fireEvent.click(topBar().getByRole("button", { name: "Unblock" }));
    await waitFor(() => expect(calls(second.fetchImpl, "POST", "/api/v1/sprints/sprint-56/unblock")).toHaveLength(1));
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    expect(screen.queryByRole("menuitem", { name: "Block sprint" })).toBeNull();
  });
});

describe("More on the sprint page", () => {
  async function choose(item) {
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: item }));
    return screen.findByRole("dialog");
  }

  it("cancels an open sprint after saying what that means", async () => {
    const routes = sprintRoutes();
    routes["PATCH /api/v1/sprints/sprint-56"] = { id: "sprint-56", status: "cancelled" };
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    const dialog = await choose("Cancel sprint");
    expect(dialog).toHaveTextContent("nothing in it runs again");
    expect(calls(fetchImpl, "PATCH", "/api/v1/sprints/sprint-56")).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel sprint" }));
    await waitFor(() => expect(calls(fetchImpl, "PATCH", "/api/v1/sprints/sprint-56")[0].body).toEqual({ status: "cancelled" }));
    // The toast says which sprint it was.
    expect(await screen.findByText("Cancelled Sprint 56: engine truthfulness.")).toBeInTheDocument();
  });

  it("deletes a sprint and goes to its project; a refusal stays in the dialog", async () => {
    const routes = sprintRoutes();
    routes["DELETE /api/v1/sprints/sprint-56"] = reply(400, { error: "FOR-14 is running; stop it before deleting.", code: "invalid_request" });
    const { fetchImpl } = await renderSprint("/dashboard/sprints/sprint-56", routes);
    const dialog = await choose("Delete sprint");
    expect(dialog).toHaveTextContent("This cannot be undone.");
    expect(dialog).toHaveTextContent("A sprint with a task that has run or merged is not deleted");
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete sprint" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("FOR-14 is running");

    routes["DELETE /api/v1/sprints/sprint-56"] = { ok: "deleted", sprint_id: "sprint-56", project_id: "foreman" };
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete sprint" }));
    await waitFor(() => expect(window.location.pathname).toBe("/dashboard/projects/foreman"));
    expect(calls(fetchImpl, "DELETE", "/api/v1/sprints/sprint-56")).toHaveLength(2);
    expect(await screen.findByText("Deleted Sprint 56: engine truthfulness.")).toBeInTheDocument();
  });

  it("offers only Delete once a sprint is finished", async () => {
    await renderSprint(
      "/dashboard/sprints/sprint-56",
      sprintRoutes({ sprint: sprintPayload({ status: "completed", completed_at: "2025-01-02T10:00:00Z" }) }),
    );
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    expect(await screen.findByRole("menuitem", { name: "Delete sprint" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Cancel sprint" })).toBeNull();
  });
});
