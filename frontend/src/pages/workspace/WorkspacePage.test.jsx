import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { stubWidth } from "../../testing/phone";
import { activityPage, happened, on, RECENT, RECENT_URL, spendUrl, UNBLOCK_ITEM, work, YEAR, workspacePayloadAs, workspaceRoutes } from "../../testing/workspaceFixture";

/** A day on which none of the fixtures' dates is today or yesterday. */
const onAnotherDay = () => vi.useFakeTimers({ toFake: ["Date"], now: new Date(`${YEAR}-12-26T12:00:00Z`) });

/** The top bar: the state of every project's work, and what holds them all. */
const topBar = () => within(screen.getByRole("banner"));

/** What holds every project and is rarely wanted is in its menu. */
const chooseForAll = (name) => {
  fireEvent.click(topBar().getByRole("button", { name: "More" }));
  fireEvent.click(screen.getByRole("menuitem", { name }));
};
const heldButtons = () =>
  topBar()
    .getAllByRole("button")
    .map((button) => button.getAttribute("aria-label") ?? button.textContent)
    .filter((name) => /all$|^Add project$|^More$/.test(name));

const needsYouSection = () => screen.findByRole("region", { name: /Needs you/ });
/** The part of a project that works. */
const projectPart = (name) => screen.findByRole("region", { name });
/** The list of the projects that do not run. */
const idleList = () => screen.findByRole("table", { name: "Projects that do not run" });

describe("WorkspacePage", () => {
  afterEach(() => vi.useRealTimers());

  it("says what is planned for a project with no active sprint", async () => {
    const routes = workspaceRoutes();
    const payload = routes["GET /api/v1/workspace"];
    const [first, other] = payload.projects;
    routes["GET /api/v1/workspace"] = {
      projects: [
        first,
        { ...other, id: "o1", name: "Zero planned", planned_sprints: 0 },
        { ...other, id: "o2", name: "One planned", planned_sprints: 1 },
        { ...other, id: "o3", name: "Three planned", planned_sprints: 3 },
      ],
    };
    renderApp("/dashboard", createFakeFetch(routes));
    const projects = await idleList();
    const row = (name) => within(projects).getByRole("link", { name }).closest("tr");
    // The project's page has its next sprints.
    expect(within(projects).getByRole("link", { name: "Zero planned" })).toHaveAttribute("href", "/dashboard/projects/o1");
    expect(row("Zero planned")).toHaveTextContent("Nothing planned");
    expect(row("One planned")).toHaveTextContent("1 sprint planned");
    expect(row("Three planned")).toHaveTextContent("3 sprints planned");
    expect(row("Three planned")).toHaveTextContent("Nothing in the backlog");
    expect(await projectPart("Foreman")).not.toHaveTextContent(/planned/);
  });

  it("reads the workspace, needs you, the activity, the machines and the spend from their endpoints", async () => {
    const { fetchImpl } = renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    await screen.findByText("FOR-14");
    await screen.findByRole("list", { name: "Recent" });
    await screen.findByText("Spend");
    expect(fetchImpl.calls.map((call) => call.url).sort()).toEqual([
      RECENT_URL.slice(4),
      "/api/v1/machines",
      "/api/v1/needs-you?limit=5&offset=0",
      "/api/v1/session",
      spendUrl().slice(4),
      "/api/v1/workspace",
    ]);
  });

  it("begins with what waits for the person, of every project", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    const needsYou = await needsYouSection();
    expect(within(needsYou).getByRole("heading", { name: /Needs you\s*2/ })).toBeInTheDocument();
    const approval = within(needsYou).getByText("FOR-14").closest("li");
    expect(within(approval).getByText("Foreman")).toBeInTheDocument();
    expect(within(approval).getByText("Merge")).toBeInTheDocument();
    expect(approval).toHaveTextContent("Tests passed, review approved, b232eb1");
    expect(within(approval).getByText("Tests passed")).toHaveClass("checks__passed");
    expect(within(approval).getByRole("link", { name: "Make the test step report what happened" })).toHaveAttribute(
      "href",
      "/dashboard/tasks/task-merge",
    );
    const unblock = within(needsYou).getByText("FOR-15").closest("li");
    expect(within(unblock).getByText("Blocked")).toBeInTheDocument();
    // What a user weighs before unblocking: why it is blocked and where it stopped.
    expect(within(unblock).getByText("At Test: Tests failed three times")).toBeInTheDocument();
    expect(within(unblock).getByRole("button", { name: "Unblock FOR-15" })).toHaveClass("button--primary");
    const part = await projectPart("Foreman");
    expect(needsYou.compareDocumentPosition(part) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("has a part for a project that works: its sprint, its figures, the tasks that run and Pause", async () => {
    onAnotherDay();
    const routes = workspaceRoutes();
    routes["POST /api/v1/sprints/sprint-56/pause"] = { task_keys: ["FOR-13"] };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard", fetchImpl);
    const part = await projectPart("Foreman");
    expect(within(part).getByRole("link", { name: "Foreman" })).toHaveAttribute("href", "/dashboard/projects/foreman");
    expect(within(part).getByRole("link", { name: "Sprint 56: engine truthfulness" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    expect(part).toHaveTextContent("1 of 4 done, 1 running, 2 need you");
    expect(within(part).getByText("2 need you")).toHaveClass("attention");
    expect(within(part).getByText("$1.31")).toHaveClass("figures");
    expect(part).toHaveTextContent("Active 11 Nov");
    const [task, ...others] = within(within(part).getByRole("list", { name: "Running tasks" })).getAllByRole("listitem");
    expect(others).toEqual([]);
    expect(within(task).getByRole("link", { name: "Say who did it" })).toHaveAttribute("href", "/dashboard/tasks/task-x");
    expect(task).toHaveTextContent("Running");
    expect(task).toHaveTextContent("FOR-13, in Develop since 11 Nov on This server");
    // What its agent says is on the project's page.
    expect(task).not.toHaveTextContent("has not said anything yet");
    // Its tasks say that it works: the word is not said again.
    expect(within(part).queryByText("Working")).toBeNull();

    fireEvent.click(within(part).getByRole("button", { name: "Pause" }));
    expect(await screen.findByText("Paused FOR-13.")).toBeInTheDocument();
    expect(fetchImpl.calls.filter((call) => call.url === "/api/v1/sprints/sprint-56/pause")).toHaveLength(1);
  });

  it("lists the projects that do not run together, with what holds each", async () => {
    onAnotherDay();
    const routes = workspaceRoutes();
    const [foreman, other] = routes["GET /api/v1/workspace"].projects;
    const paused = {
      ...foreman,
      id: "held",
      name: "Held project",
      active_sprint: { ...foreman.active_sprint, id: "s-held", running_tasks: [] },
      work: work("paused", { paused: 3, unfinished: 3, by: "ana", at: "2026-11-02T14:02:00Z" }),
    };
    routes["GET /api/v1/workspace"].projects = [paused, foreman, { ...other, backlog: 2 }];
    renderApp("/dashboard", createFakeFetch(routes));
    const list = await idleList();
    expect(screen.getByRole("heading", { name: /^Not running/ })).toHaveTextContent("2");
    const [first, second] = within(list).getAllByRole("row").slice(1);
    expect(within(first).getByRole("link", { name: "Held project" })).toHaveAttribute("href", "/dashboard/projects/held");
    expect(within(first).getByRole("button", { name: "Paused" })).toHaveAttribute("title", "Paused by ana since 2 Nov");
    expect(within(first).getByRole("link", { name: "Sprint 56: engine truthfulness" })).toHaveAttribute("href", "/dashboard/sprints/s-held");
    expect(first).toHaveTextContent("1 of 4 done, 2 need you");
    expect(first).toHaveTextContent("$1.31Active 11 Nov");
    expect(second).toHaveTextContent("Other projectNothing planned2 tasks in the backlog");
    // The one that works comes before them.
    expect((await projectPart("Foreman")).compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("has what happened lately beside them, five and the rest when asked", async () => {
    onAnotherDay();
    const routes = workspaceRoutes();
    routes[RECENT_URL] = activityPage([
      ...RECENT,
      ...Array.from({ length: 5 }, (_, index) => happened("engine_started", { at: on("11-08"), actor: `person ${index}` })),
    ]);
    renderApp("/dashboard", createFakeFetch(routes));
    const recent = await screen.findByRole("list", { name: "Recent" });
    const rows = () => within(recent).getAllByRole("listitem").map((row) => row.textContent);
    expect(rows().slice(0, 3)).toEqual([
      "11 NovSprint started Foreman Sprint 56: engine truthfulness",
      "10 NovSprint finished Foreman Sprint 55: baseline and host safety",
      "9 NovWorker paused Other project ",
    ]);
    expect(rows()).toHaveLength(5);
    fireEvent.click(screen.getByRole("button", { name: "Show 3 more" }));
    expect(rows()).toHaveLength(8);
  });

  it("opens a reason in Recent whose row leads nowhere", async () => {
    const routes = workspaceRoutes();
    routes[RECENT_URL] = activityPage([
      happened("work_blocked", { part: "holds", sprint_title: null, actor: "ana", detail: "release freeze" }),
      happened("human.task_blocked", { part: "tasks", task_id: "task-stuck", task_key: "FOR-15", task_title: "Send triage events", actor: "ana", detail: "waits for the design" }),
    ]);
    renderApp("/dashboard", createFakeFetch(routes));
    const [block, task] = within(await screen.findByRole("list", { name: "Recent" })).getAllByRole("listitem");
    const reason = within(block).getByRole("button", { name: /^Workspace blocked: release freeze/ });
    expect(reason).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(reason);
    expect(reason).toHaveAttribute("aria-expanded", "true");
    expect(within(block).getByText(/^Workspace blocked/).parentElement).toHaveClass("recent__event--open");
    // The task has a page, which says the rest.
    expect(within(task).queryByRole("button")).toBeNull();
    expect(within(task).getByRole("link", { name: /^FOR-15 Blocked: waits for the design.* Send triage events$/ })).toHaveAttribute("href", "/dashboard/tasks/task-stuck");
  });

  it("has the machines and the spend beside them", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    const aside = await screen.findByRole("complementary", { name: "Machines, spend and recent activity" });
    const machines = (await within(aside).findByRole("heading", { name: /^Machines/ })).closest("section");
    expect(within(machines).getAllByRole("listitem").map((item) => item.textContent)).toEqual(["This server1 stepFOR-13 Develop", "gpu-boxFree"]);
    expect(within(aside).getByRole("link", { name: "Resources" })).toHaveAttribute("href", "/dashboard/machines");
    await within(aside).findByText("Spend");
    expect(within(aside).getAllByRole("term").map((term) => term.textContent)).toEqual(["Today", "This week"]);
    expect(within(aside).getAllByRole("definition").map((value) => value.textContent)).toEqual(["$4.20", "$31.50"]);
  });

  it("pauses, resumes and blocks every project from the top bar", async () => {
    const routes = workspaceRoutes();
    routes["POST /api/v1/workspace/pause"] = { task_keys: ["FOR-13", "FOR-14"] };
    routes["POST /api/v1/workspace/block"] = { block: { reason: "release freeze" } };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard", fetchImpl);
    await projectPart("Foreman");
    // A step runs and nothing is paused: Pause all and Stop all, no Resume all.
    expect(heldButtons()).toEqual(["Pause all", "Add project", "More"]);
    fireEvent.click(topBar().getByRole("button", { name: "More" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^Block all/),
      expect.stringMatching(/^Stop all/),
    ]);
    fireEvent.click(topBar().getByRole("button", { name: "Pause all" }));
    expect(await screen.findByText("Paused FOR-13 and FOR-14.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("menuitem", { name: /^Block all/ }));
    const dialog = screen.getByRole("dialog", { name: "Block every project" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Block all" }));
    expect(within(dialog).getByText("A reason is needed.")).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Why it is blocked"), { target: { value: "release freeze" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Block all" }));
    expect(await screen.findByText("Blocked the workspace.")).toBeInTheDocument();
    expect(fetchImpl.calls.find((call) => call.url === "/api/v1/workspace/block").body).toEqual({ reason: "release freeze" });
  });

  it("keeps Unblock all and Stop all when blocked while a step is still running", async () => {
    const routes = workspaceRoutes();
    routes["GET /api/v1/workspace"].block = { scope: "workspace", reason: "release freeze", by: "ana", at: "2026-11-02T14:02:00Z" };
    renderApp("/dashboard", createFakeFetch(routes));
    await projectPart("Foreman");
    expect(heldButtons()).toEqual(["Unblock all", "Add project", "More"]);
    fireEvent.click(topBar().getByRole("button", { name: "More" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([expect.stringMatching(/^Stop all/)]);
  });

  it("has the state of every project's work in the top bar, a word with how much on hover", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    expect(await topBar().findByRole("button", { name: "Working" })).toHaveAttribute("title", "1 task in 1 project");
  });

  it("says over the page what holding every project could not do", async () => {
    const routes = workspaceRoutes();
    routes["POST /api/v1/workspace/pause"] = reply(403, { error: "Only an administrator can do this.", code: "forbidden" });
    renderApp("/dashboard", createFakeFetch(routes));
    fireEvent.click(await screen.findByRole("button", { name: "Pause all" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only an administrator can do this.");
  });

  it("confirms Stop all before cutting running steps across projects", async () => {
    const routes = workspaceRoutes();
    routes["POST /api/v1/workspace/stop"] = { task_keys: ["FOR-13"] };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard", fetchImpl);
    await projectPart("Foreman");
    chooseForAll(/^Stop all/);
    expect(fetchImpl.calls.some((call) => call.url === "/api/v1/workspace/stop")).toBe(false);
    const dialog = screen.getByRole("dialog", { name: "Stop every running step" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Stop all" }));
    expect(await screen.findByText("Stopped FOR-13.")).toBeInTheDocument();
  });

  it("begins with the projects when nothing needs the person", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes({ withGateTask: false })));
    await projectPart("Foreman");
    expect(screen.queryByRole("region", { name: /Needs you/ })).toBeNull();
    expect(screen.queryByText(/^Nothing needs you/)).toBeNull();
  });

  it("says when nothing has happened yet", async () => {
    const routes = workspaceRoutes();
    routes[RECENT_URL] = activityPage([]);
    renderApp("/dashboard", createFakeFetch(routes));
    expect(await screen.findByText(/^Nothing has happened yet\./)).toBeInTheDocument();
  });

  it("approves a merge through the approve endpoint and reloads", async () => {
    const routes = workspaceRoutes();
    routes["POST /api/v1/tasks/task-merge/approve"] = () => {
      // After approval the task no longer waits.
      Object.assign(routes, workspaceRoutes({ withGateTask: false }));
      return { status: "approved", next_step: "merge", engine_resident: true, message: "ignored" };
    };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard", fetchImpl);

    const button = await screen.findByRole("button", { name: "Approve FOR-14" });
    fireEvent.click(button);

    await waitFor(() => expect(screen.queryByRole("region", { name: /Needs you/ })).toBeNull());
    expect(fetchImpl.calls.some((call) => call.method === "POST" && call.url === "/api/v1/tasks/task-merge/approve")).toBe(true);
    // The projects table's counts are reloaded too.
    await waitFor(() => expect(fetchImpl.calls.filter((call) => call.url === "/api/v1/workspace")).toHaveLength(2));
    expect(screen.getByRole("status")).toHaveTextContent("Approved FOR-14. Foreman goes on with Merge.");
  });

  it("lists a question an agent asked, and Answer goes to the task page", async () => {
    const routes = workspaceRoutes();
    routes["GET /api/v1/needs-you?limit=5&offset=0"] = {
      items: [
        {
          kind: "answer_question",
          project_id: "foreman",
          project_name: "Foreman",
          sprint_id: "sprint-56",
          sprint_title: "Sprint 56: engine truthfulness",
          task_id: "task-ask",
          task_key: "FOR-16",
          task_title: "Store the thing",
          since: "2026-11-11T10:00:00Z",
          question: {
            question: "Which store holds it?",
            options: ["SQLite", "A file"],
            recommendation: { option: 1, why: "Source of truth." },
            step: "develop",
          },
        },
      ],
      total: 1,
      limit: 5,
      offset: 0,
    };
    renderApp("/dashboard", createFakeFetch(routes));
    const row = (await screen.findByText("FOR-16")).closest("li");
    expect(within(row).getByText("Question")).toBeInTheDocument();
    expect(row).toHaveTextContent("Which store holds it?Store the thing");
    fireEvent.click(within(row).getByRole("button", { name: "Answer FOR-16" }));
    await waitFor(() => expect(window.location.pathname).toBe("/dashboard/tasks/task-ask"));
  });

  it("shows an approval the API refused as a sentence", async () => {
    const routes = workspaceRoutes();
    routes["POST /api/v1/tasks/task-merge/approve"] = reply(409, {
      error: "Failed to approve: task is not at a human gate",
      code: "action_failed",
    });
    renderApp("/dashboard", createFakeFetch(routes));
    fireEvent.click(await screen.findByRole("button", { name: "Approve FOR-14" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Failed to approve: task is not at a human gate.");
  });

  it("shows an API error as a sentence", async () => {
    const routes = workspaceRoutes();
    // (A 401 is not shown in the page: it brings up the sign-in page. See App.test.)
    routes["GET /api/v1/workspace"] = reply(500, { error: "The database is locked", code: "internal_error" });
    renderApp("/dashboard", createFakeFetch(routes));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The database is locked.",
    );
  });

  it("shows placeholder rows only after 200 ms of loading", async () => {
    vi.useFakeTimers();
    const routes = workspaceRoutes();
    routes["GET /api/v1/workspace"] = () => new Promise(() => {});
    const { container } = renderApp("/dashboard", createFakeFetch(routes));
    expect(container.querySelectorAll(".table__placeholder")).toHaveLength(0);
    act(() => vi.advanceTimersByTime(200));
    expect(container.querySelectorAll(".table__placeholder").length).toBeGreaterThan(0);
  });

  it("caps Needs you at five and loads the rest from the server on Show all", async () => {
    const routes = workspaceRoutes({ withGateTask: false });
    const items = Array.from({ length: 7 }, (_, index) => ({
      ...UNBLOCK_ITEM,
      task_id: `t${index}`,
      task_key: `FOR-${100 + index}`,
      task_title: `Stuck ${index}`,
    }));
    routes["GET /api/v1/needs-you?limit=5&offset=0"] = { items: items.slice(0, 5), total: 7 };
    routes["GET /api/v1/needs-you?limit=2&offset=5"] = { items: items.slice(5), total: 7 };
    renderApp("/dashboard", createFakeFetch(routes));

    await screen.findByText("FOR-100");
    expect(screen.queryByText("FOR-105")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show all 7" }));
    expect(await screen.findByText("FOR-106")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(screen.queryByText("FOR-106")).toBeNull();
  });
});

describe("someone who may not hold every project", () => {
  it("is not offered Pause all, Stop all or Block all when the server says so, and can still add a project", async () => {
    const routes = workspaceRoutes();
    routes["GET /api/v1/workspace"] = workspacePayloadAs("owner");
    renderApp("/dashboard", createFakeFetch(routes));
    await projectPart("Foreman");
    expect(heldButtons()).toEqual(["Add project"]);
  });
});

describe("adding a project", () => {
  it("registers a repository and opens the new project", async () => {
    const routes = workspaceRoutes();
    routes["GET /api/v1/workflows"] = { workflows: [{ id: "development", name: "Standard Development" }, { id: "light", name: "Light" }] };
    routes["POST /api/v1/projects"] = { id: "shop", name: "Shop", repo_path: "/srv/shop", workflow_id: "light" };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard", fetchImpl);

    fireEvent.click(await screen.findByRole("button", { name: "Add project" }));
    const dialog = await screen.findByRole("dialog", { name: "Add a project" });
    // Nothing is sent until both the name and the folder are given.
    fireEvent.click(within(dialog).getByRole("button", { name: "Add project" }));
    expect(within(dialog).getByText("A project needs a name.")).toBeInTheDocument();
    expect(within(dialog).getByText("Say where the repository is.")).toBeInTheDocument();
    expect(fetchImpl.calls.some((call) => call.method === "POST")).toBe(false);

    fireEvent.change(within(dialog).getByLabelText(/^Name/), { target: { value: " Shop " } });
    fireEvent.change(within(dialog).getByLabelText(/^Repository folder/), { target: { value: "/srv/shop" } });
    await within(dialog).findByRole("option", { name: "Light" });
    fireEvent.change(within(dialog).getByLabelText("Workflow"), { target: { value: "light" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Add project" }));

    await waitFor(() => expect(window.location.pathname).toBe("/dashboard/projects/shop"));
    const sent = fetchImpl.calls.find((call) => call.method === "POST" && call.url === "/api/v1/projects");
    expect(sent.body).toEqual({ name: "Shop", repo_path: "/srv/shop", workflow_id: "light" });
  });

  it("keeps the dialog open with the API's sentence when the folder is refused", async () => {
    const routes = workspaceRoutes();
    routes["GET /api/v1/workflows"] = { workflows: [{ id: "development", name: "Standard Development" }] };
    routes["POST /api/v1/projects"] = reply(400, { error: "Repo path does not exist: /nowhere", code: "invalid_request" });
    renderApp("/dashboard", createFakeFetch(routes));
    fireEvent.click(await screen.findByRole("button", { name: "Add project" }));
    const dialog = await screen.findByRole("dialog", { name: "Add a project" });
    fireEvent.change(within(dialog).getByLabelText(/^Name/), { target: { value: "Shop" } });
    fireEvent.change(within(dialog).getByLabelText(/^Repository folder/), { target: { value: "/nowhere" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Add project" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Repo path does not exist: /nowhere");
  });
});

describe("notes in Needs you", () => {
  it("shows one line per project with reported notes, linking to the Notes tab", async () => {
    const routes = workspaceRoutes();
    routes["GET /api/v1/needs-you?limit=5&offset=0"] = {
      items: [
        {
          kind: "decide_notes",
          project_id: "foreman",
          project_name: "Foreman",
          sprint_id: "",
          sprint_title: null,
          task_id: null,
          task_key: null,
          task_title: null,
          since: "2026-11-30T10:00:00Z",
          count: 2,
        },
      ],
      total: 1,
    };
    renderApp("/dashboard", createFakeFetch(routes));
    const link = await screen.findByRole("link", { name: "2 notes to decide" });
    expect(link).toHaveAttribute("href", "/dashboard/projects/foreman/settings/notes");
    expect(link.closest("li")).toHaveTextContent("Notes");
    // The button leads where the words do: notes are decided there.
    fireEvent.click(screen.getByRole("button", { name: "Review 2 notes" }));
    expect(window.location.pathname).toBe("/dashboard/projects/foreman/settings/notes");
  });
});

describe("findings in Needs you", () => {
  it("shows one line per project for undecided S1 and S2 findings linking to the filtered tab", async () => {
    const routes = workspaceRoutes();
    routes["GET /api/v1/needs-you?limit=5&offset=0"] = {
      items: [
        {
          kind: "decide_findings",
          project_id: "foreman",
          project_name: "Foreman",
          sprint_id: null,
          sprint_title: null,
          task_id: null,
          task_key: null,
          task_title: null,
          since: "2026-11-30T10:00:00Z",
          count: 2,
        },
      ],
      total: 1,
    };
    renderApp("/dashboard", createFakeFetch(routes));
    const link = await screen.findByRole("link", { name: "2 findings to decide" });
    expect(link).toHaveAttribute(
      "href",
      "/dashboard/projects/foreman/findings?state=open%2Copen_again&severity=S1%2CS2",
    );
    expect(link.closest("li")).toHaveTextContent("Findings");
    fireEvent.click(screen.getByRole("button", { name: "Review 2 findings" }));
    expect(window.location.pathname + window.location.search).toBe(
      "/dashboard/projects/foreman/findings?state=open%2Copen_again&severity=S1%2CS2",
    );
  });
});

describe("a sprint's title on the workspace", () => {
  it("is whole in Recent and in the projects, with a colon in it and without", async () => {
    onAnotherDay();
    const titles = ["What Foreman keeps and says is right: waits, and what they wait for", "The new look, on every page"];
    const routes = workspaceRoutes();
    routes[RECENT_URL] = activityPage(
      titles.map((title, index) => happened("sprint_finished", { at: on(`11-1${index}`), sprint_id: `s${index}`, sprint_title: title })),
    );
    const payload = routes["GET /api/v1/workspace"];
    payload.projects = titles.map((title, index) => ({
      ...payload.projects[0],
      id: `p${index}`,
      name: `Project ${index}`,
      active_sprint: { ...payload.projects[0].active_sprint, id: `s${index}`, title },
    }));
    renderApp("/dashboard", createFakeFetch(routes));
    const recent = await screen.findByRole("list", { name: "Recent" });
    for (const [index, title] of titles.entries()) {
      const said = within(recent).getByText(title);
      expect(said.closest("a")).toHaveAttribute("href", `/dashboard/sprints/s${index}`);
      expect(said.title).toMatch(title);
      expect(within(await projectPart(`Project ${index}`)).getByRole("link", { name: title })).toBeInTheDocument();
    }
  });
});

describe("the projects on a phone", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("have everything the wide page shows, with nothing to open", async () => {
    stubWidth(390);
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    const part = await projectPart("Foreman");
    expect(within(part).getByRole("link", { name: "Say who did it" })).toBeInTheDocument();
    expect(within(part).getByRole("link", { name: "Sprint 56: engine truthfulness" })).toBeInTheDocument();
    expect(part).toHaveTextContent("1 of 4 done, 1 running, 2 need you");
    expect(within(part).getByRole("button", { name: "Pause" })).toBeInTheDocument();
    const other = within(await idleList()).getByRole("link", { name: "Other project" }).closest("tr");
    expect(other).toHaveTextContent("Nothing planned");
  });
});
