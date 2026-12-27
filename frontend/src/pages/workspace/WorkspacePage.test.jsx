import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { stubWidth } from "../../testing/phone";
import { milestone, on, UNBLOCK_ITEM, YEAR, workspacePayloadAs, workspaceRoutes } from "../../testing/workspaceFixture";

// A milestone says the day and the clock time; the clock depends on the
// machine's time zone, so rows are compared without it.
const CLOCK = /, \d{2}:\d{2}/;
const withoutClock = (row) => {
  expect(row.textContent).toMatch(CLOCK);
  return row.textContent.replace(CLOCK, "");
};

/** A day on which none of the fixtures' dates is today or yesterday. */
const onAnotherDay = () => vi.useFakeTimers({ toFake: ["Date"], now: new Date(`${YEAR}-12-26T12:00:00Z`) });

/** What holds every project and is rarely wanted is in the menu of the Projects band. */
const chooseForAll = (name) => {
  fireEvent.click(within(projectsSection()).getByRole("button", { name: "More" }));
  fireEvent.click(screen.getByRole("menuitem", { name }));
};


function needsYouSection() {
  return screen.getByRole("region", { name: /Needs you/ });
}

function projectsSection() {
  return screen.getByRole("region", { name: /^Projects/ });
}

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
    const projects = await screen.findByRole("table", { name: "Projects" });
    const row = (name) => within(projects).getByRole("link", { name }).closest("tr");
    expect(within(row("Zero planned")).getByText("None, nothing planned")).toBeInTheDocument();
    expect(within(row("One planned")).getByText("None, 1 planned")).toBeInTheDocument();
    expect(within(row("Three planned")).getByText("None, 3 planned")).toBeInTheDocument();
    expect(within(row("Foreman")).queryByText(/planned/)).toBeNull();
  });

  it("reads the workspace, needs you and milestones from their endpoints", async () => {
    const { fetchImpl } = renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    await screen.findByText("FOR-14");
    await screen.findByRole("table", { name: "Recent milestones" });
    expect(fetchImpl.calls.map((call) => call.url).sort()).toEqual([
      "/api/v1/milestones?limit=10",
      "/api/v1/needs-you?limit=5&offset=0",
      "/api/v1/session",
      "/api/v1/workspace",
    ]);
  });

  it("renders Needs you, the projects and recent milestones", async () => {
    onAnotherDay();
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));

    const needsYou = await waitFor(() => {
      const section = needsYouSection();
      within(section).getByText("FOR-14");
      return section;
    });
    expect(within(needsYou).getByRole("heading", { name: /Needs you\s*2/ })).toBeInTheDocument();
    const approval = within(needsYou).getByText("FOR-14").closest("tr");
    expect(within(approval).getByText("Foreman")).toBeInTheDocument();
    expect(within(approval).getByText("Approve merge")).toBeInTheDocument();
    expect(approval).toHaveTextContent("tests passed, review approved, b232eb1");
    expect(within(approval).getByText("tests passed")).toHaveClass("checks__passed");
    expect(within(approval).getByText("b232eb1")).toBeInTheDocument();
    expect(within(approval).getByRole("link", { name: "Make the test step report what happened" })).toHaveAttribute(
      "href",
      "/dashboard/tasks/task-merge",
    );
    const unblock = within(needsYou).getByText("FOR-15").closest("tr");
    expect(within(unblock).getByText("Blocked")).toBeInTheDocument();
    // What a user weighs before unblocking: why it is blocked and where it stopped.
    expect(within(unblock).getByText("Tests failed three times")).toBeInTheDocument();
    expect(within(unblock).getByRole("cell", { name: "at Test" })).toBeInTheDocument();
    expect(within(unblock).getByRole("button", { name: "Unblock FOR-15" })).toHaveClass("button--ordinary");

    const projects = await waitFor(() => {
      const section = projectsSection();
      within(section).getByRole("link", { name: "Foreman" });
      return section;
    });
    const foremanRow = within(projects).getByRole("link", { name: "Foreman" }).closest("tr");
    expect(within(projects).getByRole("link", { name: "Foreman" })).toHaveAttribute("href", "/dashboard/projects/foreman");
    expect(within(foremanRow).getByText("/srv/foreman")).toBeInTheDocument();
    expect(within(foremanRow).getByText("main")).toBeInTheDocument();
    // What its work is doing now: the active sprint's status line (ADR-0043).
    expect(within(foremanRow).getByText("Working on FOR-13 Develop")).toBeInTheDocument();
    expect(within(foremanRow).getByRole("link", { name: "Sprint 56: engine truthfulness" })).toHaveAttribute(
      "href",
      "/dashboard/sprints/sprint-56",
    );
    expect(foremanRow).toHaveTextContent("2 need you, 1 to do, 1 done");
    expect(within(foremanRow).getByText("2 need you")).toHaveClass("attention");
    expect(within(foremanRow).getByText("$1.31")).toHaveClass("figures");
    expect(within(foremanRow).getByText("2")).toHaveClass("attention");
    expect(within(foremanRow).getByRole("link", { name: "Foreman backlog, 4" })).toHaveAttribute(
      "href",
      "/dashboard/projects/foreman/backlog",
    );
    expect(within(foremanRow).getByRole("link", { name: "Started: Sprint 56: engine truthfulness" })).toHaveAttribute(
      "href",
      "/dashboard/sprints/sprint-56",
    );
    expect(within(foremanRow).getByText(/^11 Nov, \d{2}:\d{2}$/)).toBeInTheDocument();

    const otherRow = within(projects).getByRole("link", { name: "Other project" }).closest("tr");
    expect(within(otherRow).getByText("Not started")).toBeInTheDocument();
    expect(within(otherRow).getByText("None, nothing planned")).toBeInTheDocument();
    expect(within(otherRow).getByText("nothing yet")).toBeInTheDocument();

    const recent = await screen.findByRole("table", { name: "Recent milestones" });
    expect(within(recent).getAllByRole("columnheader").map((cell) => cell.textContent)).toContain("About");
    expect(within(recent).queryByRole("columnheader", { name: "Sprint or engine" })).toBeNull();
    const rows = within(recent).getAllByRole("row").slice(1);
    expect(rows.map(withoutClock)).toEqual([
      "11 NovForemanStartedSprint 56: engine truthfulness",
      "10 NovForemanFinishedSprint 55: baseline and host safety",
      "9 NovOther projectPausedWorkerana",
    ]);
  });

  it("pauses, resumes and blocks every project from the band of the projects", async () => {
    const routes = workspaceRoutes();
    routes["POST /api/v1/workspace/pause"] = { task_keys: ["FOR-13", "FOR-14"] };
    routes["POST /api/v1/workspace/block"] = { block: { reason: "release freeze" } };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard", fetchImpl);
    await waitFor(() => {
      const section = projectsSection();
      within(section).getByRole("link", { name: "Foreman" });
      return section;
    });
    const heading = projectsSection();
    // A step runs and nothing is paused: Pause all and Stop all, no Resume all.
    const names = () => within(heading).getAllByRole("button").map((button) => button.getAttribute("aria-label") ?? button.textContent);
    expect(names()).toEqual(["Pause all", "Add project", "More"]);
    fireEvent.click(within(heading).getByRole("button", { name: "More" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^Block all/),
      expect.stringMatching(/^Stop all/),
    ]);
    fireEvent.click(within(heading).getByRole("button", { name: "Pause all" }));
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
    await waitFor(() => {
      const section = projectsSection();
      within(section).getByRole("link", { name: "Foreman" });
      return section;
    });
    expect(
      within(projectsSection()).getAllByRole("button").map((button) => button.getAttribute("aria-label") ?? button.textContent),
    ).toEqual(["Unblock all", "Add project", "More"]);
    fireEvent.click(within(projectsSection()).getByRole("button", { name: "More" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([expect.stringMatching(/^Stop all/)]);
  });

  it("has the line of every project's work beside its title", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    expect(await within(screen.getByRole("banner")).findByText("Working on 1 task in 1 project")).toBeInTheDocument();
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
    await waitFor(() => {
      const section = projectsSection();
      within(section).getByRole("link", { name: "Foreman" });
      return section;
    });
    chooseForAll(/^Stop all/);
    expect(fetchImpl.calls.some((call) => call.url === "/api/v1/workspace/stop")).toBe(false);
    const dialog = screen.getByRole("dialog", { name: "Stop every running step" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Stop all" }));
    expect(await screen.findByText("Stopped FOR-13.")).toBeInTheDocument();
  });

  it("says nothing needs you when nothing does", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes({ withGateTask: false })));
    expect(await screen.findByText(/^Nothing needs you\./)).toBeInTheDocument();
    expect(within(needsYouSection()).queryByRole("table")).toBeNull();
  });

  it("says when nothing has happened yet", async () => {
    const routes = workspaceRoutes();
    routes["GET /api/v1/milestones?limit=10"] = { milestones: [], total: 0 };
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

    expect(await screen.findByText(/^Nothing needs you\./)).toBeInTheDocument();
    expect(fetchImpl.calls.some((call) => call.method === "POST" && call.url === "/api/v1/tasks/task-merge/approve")).toBe(true);
    // The projects table's counts are reloaded too.
    await waitFor(() => expect(fetchImpl.calls.filter((call) => call.url === "/api/v1/workspace")).toHaveLength(2));
    expect(screen.getByRole("status")).toHaveTextContent("Approved FOR-14. Foreman goes on with Merge.");
  });

  it("lists a question an agent asked with its options, and Answer goes to the task page", async () => {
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
    const row = (await screen.findByText("FOR-16")).closest("tr");
    expect(within(row).getByText("Answer question")).toBeInTheDocument();
    expect(row).toHaveTextContent("Which store holds it?");
    expect(row).toHaveTextContent("2 options, recommends 1, at Develop");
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
    expect(await within(await screen.findByRole("region", { name: "Projects" })).findByRole("alert")).toHaveTextContent(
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
    await waitFor(() => {
      const section = projectsSection();
      within(section).getByRole("link", { name: "Foreman" });
      return section;
    });
    const heading = projectsSection();
    expect(within(heading).getAllByRole("button").map((button) => button.textContent)).toEqual(["Add project"]);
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
    expect(link).toHaveAttribute("href", "/dashboard/projects/foreman/notes");
    expect(link.closest("tr")).toHaveTextContent("Decide notes");
    expect(link.closest("tr")).toHaveTextContent("reported by agents");
    // The button leads where the words do: notes are decided there.
    fireEvent.click(screen.getByRole("button", { name: "Review 2 notes" }));
    expect(window.location.pathname).toBe("/dashboard/projects/foreman/notes");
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
    expect(link.closest("tr")).toHaveTextContent("Decide findings");
    expect(link.closest("tr")).toHaveTextContent("S1 and S2");
    fireEvent.click(screen.getByRole("button", { name: "Review 2 findings" }));
    expect(window.location.pathname + window.location.search).toBe(
      "/dashboard/projects/foreman/findings?state=open%2Copen_again&severity=S1%2CS2",
    );
  });
});

describe("a sprint's title on the workspace", () => {
  it("is whole in Recent activity and in Last change, with a colon in it and without", async () => {
    onAnotherDay();
    const titles = ["What Foreman keeps and says is right: waits, and what they wait for", "The new look, on every page"];
    const routes = workspaceRoutes();
    routes["GET /api/v1/milestones?limit=10"] = {
      milestones: titles.map((title, index) => milestone("sprint_finished", { at: on(`11-1${index}`), sprint_id: `s${index}`, sprint_title: title })),
      total: 2,
    };
    const payload = routes["GET /api/v1/workspace"];
    payload.projects = titles.map((title, index) => ({
      ...payload.projects[0],
      id: `p${index}`,
      name: `Project ${index}`,
      latest_milestone: milestone("sprint_started", { sprint_id: `s${index}`, sprint_title: title }),
    }));
    renderApp("/dashboard", createFakeFetch(routes));
    const recent = await screen.findByRole("table", { name: "Recent milestones" });
    const projects = await screen.findByRole("table", { name: "Projects" });
    titles.forEach((title, index) => {
      const link = within(recent).getByRole("link", { name: title });
      expect(link).toHaveAttribute("href", `/dashboard/sprints/s${index}`);
      expect(link).toHaveAttribute("title", title);
      expect(within(projects).getByRole("link", { name: `Started: ${title}` })).toHaveAttribute("href", `/dashboard/sprints/s${index}`);
    });
  });
});

describe("the projects on a phone", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("are two lines each, and a row opens to everything the wide table shows", async () => {
    onAnotherDay();
    stubWidth(390);
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    const projects = await screen.findByRole("table", { name: "Projects" });
    const row = within(projects).getByRole("link", { name: "Foreman" }).closest("tr");
    expect(within(row).getByText("Working on FOR-13 Develop")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: "Sprint 56: engine truthfulness" })).toBeInTheDocument();
    expect(within(projects).queryByText("/srv/foreman")).toBeNull();

    const more = within(row).getByRole("button", { name: "More about Foreman" });
    expect(more).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(more);
    expect(within(projects).getByRole("button", { name: "More about Foreman" })).toHaveAttribute("aria-expanded", "true");
    const facts = within(projects).getByText("Location").closest("dl");
    expect([...facts.querySelectorAll("dt")].map((term) => term.textContent)).toEqual([
      "Location",
      "Branch",
      "Tasks",
      "Sprint spend",
      "Needs you",
      "Backlog",
      "Last change",
    ]);
    expect(facts).toHaveTextContent("/srv/foreman");
    expect(facts).toHaveTextContent("2 need you, 1 to do, 1 done");
    expect(within(facts).getByRole("link", { name: "Foreman backlog, 4" })).toBeInTheDocument();
    expect(within(facts).getByRole("link", { name: "Started: Sprint 56: engine truthfulness" })).toBeInTheDocument();

    fireEvent.click(within(projects).getByRole("button", { name: "More about Foreman" }));
    expect(within(projects).queryByText("Location")).toBeNull();
  });
});
