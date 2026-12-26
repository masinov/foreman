import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import {
  ACCEPTED,
  ACTIVE,
  backlogPayload,
  backlogRoutes,
  backlogTask,
  backlogUrl,
  FILED,
  FOREMAN_STARTS,
  PLANNED,
  QUEUE_URL,
} from "../../testing/projectFixture";

const PATH = "/dashboard/projects/foreman/backlog";

// `url` is a path or a route key such as backlogUrl() ("GET /api/v1/...").
function calls(fetchImpl, method, url) {
  const path = url.replace(/^[A-Z]+ /, "");
  return fetchImpl.calls.filter((call) => call.method === method && call.url === path);
}

async function renderBacklog(routes = backlogRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp(PATH, fetchImpl);
  await screen.findByRole("region", { name: /^Backlog/ });
  return { ...utils, fetchImpl };
}

// Requests are listed apart only where Foreman starts backlog work on its own.
const STARTS = { foreman: FOREMAN_STARTS };
const requestsSection = () => screen.getByRole("region", { name: /^Requests/ });
const backlogSection = () => screen.getByRole("region", { name: /^Backlog/ });

describe("the backlog tab", () => {
  it("is one list where a user plans everything: plan or decline, nothing to accept", async () => {
    const { fetchImpl } = await renderBacklog();
    expect(calls(fetchImpl, "GET", backlogUrl())).toHaveLength(1);
    expect(screen.queryByRole("navigation", { name: "Project" })).toBeNull();

    expect(screen.queryByRole("region", { name: /^Requests/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Accept / })).toBeNull();
    const rows = within(backlogSection()).getAllByRole("row").slice(1);
    // What an agent filed is in the same list, saying who filed it.
    expect(rows).toHaveLength(4);
    expect(within(rows[0]).getByRole("link", { name: FILED.title })).toHaveAttribute("href", "/dashboard/tasks/task-filed");
    expect(within(rows[0]).getByText("manager")).toBeInTheDocument();
    expect(within(rows[0]).getByText("9 Nov")).toBeInTheDocument();
    expect(within(rows[1]).getByRole("link", { name: ACCEPTED[0].title })).toHaveAttribute("href", "/dashboard/tasks/task-a");
    expect(within(rows[1]).getByText(/carried from Sprint 56: engine truthfulness/)).toBeInTheDocument();
    expect(within(rows[2]).getByText(/ada via github/)).toBeInTheDocument();
    expect(within(rows[3]).getByText("Feature")).toBeInTheDocument();
    for (const row of rows) expect(within(row).getByRole("button", { name: /^Decline / })).toBeInTheDocument();
  });

  it("names the responsible person beside who filed a task, when there is one", async () => {
    const named = backlogTask("task-named", "Name the runner in the log", "accepted", {
      responsible: { id: "person-ana", login: "ana", name: "Ana Example" },
    });
    await renderBacklog(backlogRoutes([named, ACCEPTED[2]]));
    const rows = within(backlogSection()).getAllByRole("row").slice(1);
    expect(within(rows[0]).getByText(/, responsible: Ana Example$/)).toBeInTheDocument();
    expect(rows[1]).not.toHaveTextContent("responsible");
  });

  it("lists requests apart where Foreman starts backlog work, and says how many it has started", async () => {
    await renderBacklog(backlogRoutes([FILED, ...ACCEPTED], STARTS));
    const requests = requestsSection();
    expect(within(requests).getByRole("link", { name: FILED.title })).toBeInTheDocument();
    expect(within(requests).getByRole("button", { name: `Accept ${FILED.title}` })).toBeInTheDocument();
    fireEvent.click(within(requests).getByRole("button", { name: `Actions for ${FILED.title}` }));
    expect(within(requests).getByRole("menuitem", { name: "Decline" })).toBeInTheDocument();

    const backlog = backlogSection();
    expect(within(backlog).getAllByRole("row").slice(1)).toHaveLength(3);
    expect(within(backlog).queryByRole("link", { name: FILED.title })).toBeNull();
    expect(within(backlog).getByText("Foreman has started 1 of 5 this sprint")).toBeInTheDocument();
    // A request can be planned straight into a sprint: it is selectable too.
    expect(within(requests).getByRole("checkbox", { name: `Select: ${FILED.title}` })).toBeInTheDocument();
    const selectAllReqs = within(requests).getByRole("checkbox", { name: "Select every request" });
    fireEvent.click(selectAllReqs);
    expect(within(requests).getByRole("checkbox", { name: `Select: ${FILED.title}` })).toBeChecked();
  });

  it("has no requests list when there are none", async () => {
    await renderBacklog(backlogRoutes([...ACCEPTED], STARTS));
    expect(screen.queryByRole("region", { name: /^Requests/ })).toBeNull();
  });

  it("shows each task's key column in both the backlog and requests tables", async () => {
    const req = backlogTask("task-req-key", "Filed with key", "filed", {
      task_key: "FOR-21",
      created_by: "manager",
    });
    const acc = backlogTask("task-acc-key", "Accepted with key", "accepted", {
      task_key: "FOR-22",
    });
    await renderBacklog(backlogRoutes([req, acc], STARTS));
    expect(within(requestsSection()).getByRole("columnheader", { name: "Key" })).toBeInTheDocument();
    expect(within(requestsSection()).getByText("FOR-21")).toBeInTheDocument();
    expect(within(backlogSection()).getByRole("columnheader", { name: "Key" })).toBeInTheDocument();
    expect(within(backlogSection()).getByText("FOR-22")).toBeInTheDocument();
  });

  it("says the backlog is empty when it is", async () => {
    await renderBacklog(backlogRoutes([]));
    expect(within(backlogSection()).getByText("The backlog is empty.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Plan" })).toBeDisabled();
  });

  it("shows an API failure as a sentence", async () => {
    const routes = backlogRoutes();
    routes[backlogUrl()] = reply(404, { error: "Project not found: foreman.", code: "not_found" });
    renderApp(PATH, createFakeFetch(routes));
    expect(await screen.findByText("Project not found: foreman.")).toBeInTheDocument();
  });
});

describe("accepting and declining a request", () => {
  it.each([
    ["Accept", "accept", /Accepted Retry the webhook on a timeout/],
    ["Decline", "decline", /Declined Retry the webhook on a timeout/],
  ])("%s calls its endpoint, reloads and the row leaves", async (button, endpoint, sentence) => {
    const routes = backlogRoutes(undefined, STARTS);
    routes[`POST /api/v1/tasks/task-filed/${endpoint}`] = { id: "task-filed" };
    const { fetchImpl } = await renderBacklog(routes);
    // After the change the API no longer lists it as filed.
    routes[backlogUrl()] = backlogPayload([...ACCEPTED], STARTS);
    routes["GET /api/v1/workspace"] = {
      ...(await (await fetchImpl("/api/v1/workspace")).json()),
    };

    if (button === "Accept") {
      fireEvent.click(within(requestsSection()).getByRole("button", { name: `Accept ${FILED.title}` }));
    } else {
      fireEvent.click(within(requestsSection()).getByRole("button", { name: `Actions for ${FILED.title}` }));
      fireEvent.click(within(requestsSection()).getByRole("menuitem", { name: "Decline" }));
      const dialog = screen.getByRole("dialog", { name: `Decline ${FILED.task_key || FILED.title}` });
      fireEvent.click(within(dialog).getByRole("button", { name: "Decline task" }));
    }
    expect(await screen.findByText(sentence)).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", `/api/v1/tasks/task-filed/${endpoint}`)).toHaveLength(1);
    await waitFor(() => expect(screen.queryByRole("region", { name: /^Requests/ })).toBeNull());
    // The tab count is read again from the workspace.
    await waitFor(() => expect(calls(fetchImpl, "GET", "/api/v1/workspace").length).toBeGreaterThan(2));
  });

  it("declines backlog work from the one list where there are no requests", async () => {
    const routes = backlogRoutes();
    routes["POST /api/v1/tasks/task-a/decline"] = { id: "task-a" };
    const { fetchImpl } = await renderBacklog(routes);
    fireEvent.click(within(backlogSection()).getByRole("button", { name: `Decline ${ACCEPTED[0].title}` }));
    const dialog = screen.getByRole("dialog", { name: `Decline ${ACCEPTED[0].task_key || ACCEPTED[0].title}` });
    fireEvent.click(within(dialog).getByRole("button", { name: "Decline task" }));
    expect(await screen.findByText(`Declined ${ACCEPTED[0].title}.`)).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/task-a/decline")).toHaveLength(1);
  });

  it("shows a refusal as a sentence and keeps the row", async () => {
    const routes = backlogRoutes(undefined, STARTS);
    routes["POST /api/v1/tasks/task-filed/accept"] = reply(422, {
      error: "Task task-filed is already accepted.",
      code: "validation_error",
    });
    await renderBacklog(routes);
    fireEvent.click(within(requestsSection()).getByRole("button", { name: `Accept ${FILED.title}` }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Task task-filed is already accepted.");
    expect(within(requestsSection()).getByRole("link", { name: FILED.title })).toBeInTheDocument();
  });
});

describe("selecting and planning", () => {
  it("has accessible checkboxes, a select-all, and Plan disabled with nothing selected", async () => {
    await renderBacklog();
    const section = backlogSection();
    const plan = screen.getByRole("button", { name: "Plan" });
    const all = within(section).getByRole("checkbox", { name: "Select every task in the backlog" });
    expect(plan).toBeDisabled();

    const first = within(section).getByRole("checkbox", { name: `Select: ${ACCEPTED[0].title}` });
    first.focus();
    expect(first).toHaveFocus();
    // A checkbox toggles with Space; a click is what the browser does for it.
    fireEvent.click(first);
    expect(first).toBeChecked();
    expect(plan).toBeEnabled();
    expect(all.indeterminate).toBe(true);

    fireEvent.click(all);
    for (const task of ACCEPTED) {
      expect(within(section).getByRole("checkbox", { name: `Select: ${task.title}` })).toBeChecked();
    }
    expect(all).toBeChecked();
    fireEvent.click(all);
    expect(plan).toBeDisabled();
    expect(all).not.toBeChecked();
  });

  it("lists a new sprint and every planned or active sprint to plan into", async () => {
    await renderBacklog();
    const select = screen.getByRole("combobox", { name: "Plan selected into" });
    expect(within(select).getAllByRole("option").map((option) => [option.value, option.textContent])).toEqual([
      ["new", "A new sprint"],
      ["sprint-56", "Sprint 56: engine truthfulness (active)"],
      ["sprint-57", "Sprint 57: next (planned)"],
    ]);
  });

  it("plans the selected tasks into an existing sprint, reloads, and the rows leave", async () => {
    const routes = backlogRoutes();
    routes["POST /api/v1/projects/foreman/backlog/plan"] = {
      sprint: { id: "sprint-57", title: PLANNED.title },
      created_sprint: false,
      task_ids: ["task-a", "task-c"],
    };
    const { fetchImpl } = await renderBacklog(routes);
    const section = backlogSection();
    fireEvent.click(within(section).getByRole("checkbox", { name: `Select: ${ACCEPTED[0].title}` }));
    fireEvent.click(within(section).getByRole("checkbox", { name: `Select: ${ACCEPTED[2].title}` }));
    fireEvent.change(screen.getByRole("combobox", { name: "Plan selected into" }), {
      target: { value: "sprint-57" },
    });
    routes[backlogUrl()] = backlogPayload([FILED, ACCEPTED[1]]);
    fireEvent.click(screen.getByRole("button", { name: "Plan" }));

    expect(await screen.findByText("2 tasks planned into Sprint 57: next.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog/plan")[0].body).toEqual({
      task_ids: ["task-a", "task-c"],
      sprint_id: "sprint-57",
    });
    // The header, and the two tasks that were not planned.
    await waitFor(() => expect(within(backlogSection()).getAllByRole("row")).toHaveLength(3));
    expect(within(backlogSection()).queryByRole("link", { name: ACCEPTED[0].title })).toBeNull();
    expect(screen.getByRole("button", { name: "Plan" })).toBeDisabled();
  });

  it("shows a refusal to plan into an existing sprint as a sentence", async () => {
    const routes = backlogRoutes();
    routes["POST /api/v1/projects/foreman/backlog/plan"] = reply(422, {
      error: "Sprint sprint-56 is completed and cannot take tasks.",
      code: "validation_error",
    });
    await renderBacklog(routes);
    const section = backlogSection();
    fireEvent.click(within(section).getByRole("checkbox", { name: `Select: ${ACCEPTED[0].title}` }));
    fireEvent.change(screen.getByRole("combobox", { name: "Plan selected into" }), {
      target: { value: "sprint-56" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Plan" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Sprint sprint-56 is completed and cannot take tasks.");
    expect(within(section).getByRole("checkbox", { name: `Select: ${ACCEPTED[0].title}` })).toBeChecked();
  });

  it("asks for a title and goal in a dialog to plan into a new sprint", async () => {
    const routes = backlogRoutes();
    routes["POST /api/v1/projects/foreman/backlog/plan"] = {
      sprint: { id: "sprint-58", title: "Sprint 58: more" },
      created_sprint: true,
      task_ids: ["task-b"],
    };
    const { fetchImpl } = await renderBacklog(routes);
    fireEvent.click(within(backlogSection()).getByRole("checkbox", { name: `Select: ${ACCEPTED[1].title}` }));
    fireEvent.click(screen.getByRole("button", { name: "Plan" }));

    const dialog = await screen.findByRole("dialog", { name: "Plan into a new sprint" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create sprint and plan" }));
    expect(within(dialog).getByText("A sprint needs a title.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog/plan")).toHaveLength(0);

    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Sprint 58: more" } });
    fireEvent.change(within(dialog).getByLabelText("Goal"), { target: { value: "Finish the backlog." } });
    routes[backlogUrl()] = backlogPayload([FILED, ACCEPTED[0], ACCEPTED[2]]);
    fireEvent.click(within(dialog).getByRole("button", { name: "Create sprint and plan" }));

    expect(await screen.findByText("1 task planned into Sprint 58: more.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog/plan")[0].body).toEqual({
      task_ids: ["task-b"],
      new_sprint: { title: "Sprint 58: more", goal: "Finish the backlog." },
    });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("keeps the dialog open and shows a refusal for a new sprint", async () => {
    const routes = backlogRoutes();
    routes["POST /api/v1/projects/foreman/backlog/plan"] = reply(422, {
      error: "Task task-b is not accepted.",
      code: "validation_error",
    });
    await renderBacklog(routes);
    fireEvent.click(within(backlogSection()).getByRole("checkbox", { name: `Select: ${ACCEPTED[1].title}` }));
    fireEvent.click(screen.getByRole("button", { name: "Plan" }));
    const dialog = await screen.findByRole("dialog", { name: "Plan into a new sprint" });
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Sprint 58" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create sprint and plan" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Task task-b is not accepted.");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});

describe("filing a new task", () => {
  it("files title, type, description and criteria into the backlog, then reloads", async () => {
    const routes = backlogRoutes();
    routes["POST /api/v1/projects/foreman/backlog"] = reply(201, {
      id: "task-new",
      title: "Add a retry",
      status: "todo",
    });
    const { fetchImpl } = await renderBacklog(routes);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });

    fireEvent.click(within(dialog).getByRole("button", { name: "File task" }));
    expect(within(dialog).getByText("A task needs a title.")).toBeInTheDocument();

    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Add a retry" } });
    fireEvent.change(within(dialog).getByLabelText("Type"), { target: { value: "fix" } });
    fireEvent.change(within(dialog).getByLabelText("Description"), { target: { value: "It fails once." } });
    fireEvent.change(within(dialog).getByLabelText("Acceptance criteria"), { target: { value: "It retries." } });
    fireEvent.change(within(dialog).getByLabelText("Documents it rests on"), {
      target: { value: "docs/specs/engine-design-v3.md#6.3\n\n docs/adr/ADR-0041.md " },
    });
    // Waiting for other tasks is a thing of sprints; the backlog has no order to wait in.
    expect(within(dialog).queryByRole("button", { name: /wait for other tasks/ })).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "File task" }));

    expect(await screen.findByText("Filed Add a retry.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog")[0].body).toEqual({
      title: "Add a retry",
      task_type: "fix",
      description: "It fails once.",
      acceptance_criteria: "It retries.",
      rests_on: ["docs/specs/engine-design-v3.md#6.3", "docs/adr/ADR-0041.md"],
    });
    await waitFor(() => expect(calls(fetchImpl, "GET", backlogUrl()).length).toBeGreaterThan(1));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("shows a refusal in the dialog as a sentence", async () => {
    const routes = backlogRoutes();
    routes["POST /api/v1/projects/foreman/backlog"] = reply(422, {
      error: "task_type: expected one of feature, fix.",
      code: "validation_error",
    });
    await renderBacklog(routes);
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    const dialog = await screen.findByRole("dialog", { name: "New task" });
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Add a retry" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "File task" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("task_type: expected one of feature, fix.");
  });
});

describe("paging and filtering", () => {
  function manyAccepted(count, from = 0) {
    return Array.from({ length: count }, (_, index) => backlogTask(`task-m${from + index}`, `Accepted work ${from + index}`, "accepted"));
  }

  it("loads 25 rows and Show more asks the server for the next page", async () => {
    const all = manyAccepted(30);
    const routes = backlogRoutes();
    routes[backlogUrl()] = { ...backlogPayload(all.slice(0, 25), { total: 30 }), counts: { filed: 0, accepted: 30, declined: 0 } };
    routes[backlogUrl({ offset: 25 })] = { ...backlogPayload(all.slice(25), { total: 30 }), counts: { filed: 0, accepted: 30, declined: 0 } };
    const { fetchImpl } = await renderBacklog(routes);
    expect(within(backlogSection()).getAllByRole("row")).toHaveLength(26);

    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    await waitFor(() => expect(within(backlogSection()).getAllByRole("row")).toHaveLength(31));
    expect(calls(fetchImpl, "GET", backlogUrl({ offset: 25 }))).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  });

  it("filters on the server and says what is true when nothing matches", async () => {
    const routes = backlogRoutes();
    routes[backlogUrl({ q: "lease" })] = backlogPayload([ACCEPTED[1]]);
    routes[backlogUrl({ q: "zzz" })] = backlogPayload([]);
    const { fetchImpl } = await renderBacklog(routes);
    const box = screen.getByRole("searchbox", { name: "Filter the backlog" });

    fireEvent.change(box, { target: { value: "lease" } });
    await waitFor(() => expect(within(backlogSection()).getAllByRole("row")).toHaveLength(2));
    expect(calls(fetchImpl, "GET", backlogUrl({ q: "lease" }))).toHaveLength(1);
    expect(within(backlogSection()).getByRole("link", { name: ACCEPTED[1].title })).toBeInTheDocument();

    fireEvent.change(box, { target: { value: "zzz" } });
    expect(await screen.findByText("Nothing in the backlog matches “zzz”.")).toBeInTheDocument();
  });

  it("falls back to A new sprint when a chosen sprint disappears after reload", async () => {
    const routes = backlogRoutes();
    const { fetchImpl } = await renderBacklog(routes);
    const select = screen.getByRole("combobox", { name: "Plan selected into" });
    fireEvent.change(select, { target: { value: "sprint-57" } });
    expect(select).toHaveValue("sprint-57");

    fetchImpl.routes[QUEUE_URL] = {
      sprints: [ACTIVE],
      total: 1,
    };
    document.dispatchEvent(new Event("visibilitychange"));
    await waitFor(() => expect(within(select).getAllByRole("option")).toHaveLength(2));
    expect(select).toHaveValue("new");
  });
});

describe("the backlog page", () => {
  it("is a page of its own below the project: its own title, its own step in the path, no project tabs", async () => {
    await renderBacklog();
    expect(screen.getByRole("heading", { level: 1, name: "Backlog" })).toBeInTheDocument();
    const crumbs = screen.getByRole("navigation", { name: "Where you are" });
    expect(await within(crumbs).findByRole("link", { name: /Foreman/ })).toHaveAttribute("href", "/dashboard/projects/foreman");
    expect(within(crumbs).getByText("Backlog")).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("navigation", { name: "Project" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Engine" })).toBeNull();
  });
});
