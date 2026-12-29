import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import {
  ACCEPTED,
  backlogPayload,
  backlogRoutes,
  backlogTask,
  backlogUrl,
  FILED,
  FOREMAN_STARTS,
  PLANNED,
} from "../../testing/projectFixture";

const PATH = "/dashboard/projects/foreman/backlog";

// `url` is a path or a route key such as backlogUrl() ("GET /api/v1/...").
function calls(fetchImpl, method, url) {
  const path = url.replace(/^[A-Z]+ /, "");
  return fetchImpl.calls.filter((call) => call.method === method && call.url === path);
}

async function renderBacklog(routes = backlogRoutes(), path = PATH) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp(path, fetchImpl);
  await screen.findByRole("region", { name: "Tasks of the backlog" });
  return { ...utils, fetchImpl };
}

// Requests are listed apart only where Foreman starts backlog work on its own.
const STARTS = { foreman: FOREMAN_STARTS };
const requestsSection = () => screen.getByRole("region", { name: /^To accept/ });
// With no requests the tab says what they are, and the list has no groups.
const backlogSection = () => screen.queryByRole("region", { name: /^Accepted/ }) ?? screen.getByRole("region", { name: "Tasks of the backlog" });
const opened = () => screen.getByRole("complementary", { name: "The opened task" });
const search = () => decodeURIComponent(window.location.search);
const planChoice = (name) => {
  fireEvent.click(screen.getByRole("button", { name: "Plan into a sprint" }));
  fireEvent.click(screen.getByRole("menuitem", { name }));
};

describe("the backlog tab", () => {
  it("is one list where a user plans everything: plan or decline, nothing to accept", async () => {
    const { fetchImpl } = await renderBacklog();
    expect(calls(fetchImpl, "GET", backlogUrl())).toHaveLength(1);
    expect(screen.queryByRole("navigation", { name: "Project" })).toBeNull();

    expect(screen.queryByRole("region", { name: /^To accept/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Accept / })).toBeNull();
    const rows = within(backlogSection()).getAllByRole("row").slice(1);
    // What an agent filed is in the same list, saying who filed it.
    expect(rows).toHaveLength(4);
    expect(within(rows[0]).getByRole("link", { name: FILED.title })).toHaveAttribute("href", `${PATH}?task=${FILED.task_key || FILED.id}`);
    expect(within(rows[0]).getByText("manager")).toBeInTheDocument();
    expect(within(rows[0]).getByText("9 Nov")).toBeInTheDocument();
    expect(within(rows[1]).getByRole("link", { name: ACCEPTED[0].title })).toHaveAttribute("href", `${PATH}?task=${ACCEPTED[0].task_key || ACCEPTED[0].id}`);
    expect(within(rows[2]).getByText(/ada via github/)).toBeInTheDocument();
    expect(within(rows[3]).getByText("Feature")).toBeInTheDocument();
  });

  it("lists requests apart where Foreman starts backlog work, and says how many it has started", async () => {
    await renderBacklog(backlogRoutes([FILED, ...ACCEPTED], STARTS));
    const requests = requestsSection();
    expect(within(requests).getByRole("link", { name: FILED.title })).toBeInTheDocument();
    expect(within(requests).getByRole("button", { name: `Accept ${FILED.title}` })).toBeInTheDocument();
    expect(within(requests).getByRole("button", { name: `Decline ${FILED.title}` })).toBeInTheDocument();

    const backlog = backlogSection();
    expect(within(backlog).getAllByRole("row").slice(1)).toHaveLength(3);
    expect(within(backlog).queryByRole("link", { name: FILED.title })).toBeNull();
    expect(within(backlog).getByText("Foreman has started 1 of 5 this sprint")).toBeInTheDocument();
    // A request can be planned straight into a sprint: it is selectable too.
    expect(within(requests).getByRole("checkbox", { name: `Select: ${FILED.title}` })).toBeInTheDocument();
    const selectAllReqs = within(requests).getByRole("checkbox", { name: "Select all: To accept" });
    fireEvent.click(selectAllReqs);
    expect(within(requests).getByRole("checkbox", { name: `Select: ${FILED.title}` })).toBeChecked();
  });

  it("has no requests list when there are none", async () => {
    await renderBacklog(backlogRoutes([...ACCEPTED], STARTS));
    expect(screen.queryByRole("region", { name: /^To accept/ })).toBeNull();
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
      fireEvent.click(within(requestsSection()).getByRole("button", { name: `Decline ${FILED.title}` }));
      const dialog = screen.getByRole("dialog", { name: `Decline ${FILED.task_key || FILED.title}` });
      fireEvent.click(within(dialog).getByRole("button", { name: "Decline task" }));
    }
    expect(await screen.findByText(sentence)).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", `/api/v1/tasks/task-filed/${endpoint}`)).toHaveLength(1);
    await waitFor(() => expect(screen.queryByRole("region", { name: /^To accept/ })).toBeNull());
    // The tab count is read again from the workspace.
    await waitFor(() => expect(calls(fetchImpl, "GET", "/api/v1/workspace").length).toBeGreaterThan(2));
  });

  it("declines backlog work from the one list where there are no requests", async () => {
    const routes = backlogRoutes();
    routes["POST /api/v1/tasks/task-a/decline"] = { id: "task-a" };
    const { fetchImpl } = await renderBacklog(routes);
    fireEvent.click(within(backlogSection()).getByRole("link", { name: ACCEPTED[0].title }));
    fireEvent.click(within(opened()).getByRole("button", { name: /^Actions for/ }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Decline" }));
    const dialog = screen.getByRole("dialog", { name: `Decline ${ACCEPTED[0].task_key || ACCEPTED[0].title}` });
    fireEvent.click(within(dialog).getByRole("button", { name: "Decline task" }));
    expect(await screen.findByText(`Declined ${ACCEPTED[0].title}.`)).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/task-a/decline")).toHaveLength(1);
    // It has left the list, so it is not opened beside it either.
    expect(screen.queryByRole("complementary", { name: "The opened task" })).toBeNull();
    expect(search()).toBe("");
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
  it("has accessible checkboxes, a select-all, and no Plan with nothing selected", async () => {
    await renderBacklog();
    const section = backlogSection();
    const plan = () => screen.queryByRole("button", { name: "Plan into a sprint" });
    const all = within(section).getByRole("checkbox", { name: "Select all: the backlog" });
    expect(plan()).toBeNull();

    const first = within(section).getByRole("checkbox", { name: `Select: ${ACCEPTED[0].title}` });
    first.focus();
    expect(first).toHaveFocus();
    // A checkbox toggles with Space; a click is what the browser does for it.
    fireEvent.click(first);
    expect(first).toBeChecked();
    expect(plan()).toBeEnabled();
    expect(all.indeterminate).toBe(true);

    fireEvent.click(all);
    for (const task of ACCEPTED) {
      expect(within(section).getByRole("checkbox", { name: `Select: ${task.title}` })).toBeChecked();
    }
    expect(all).toBeChecked();
    fireEvent.click(all);
    expect(plan()).toBeNull();
    expect(all).not.toBeChecked();
  });

  it("lists a new sprint and every planned or active sprint to plan into", async () => {
    await renderBacklog();
    fireEvent.click(within(backlogSection()).getByRole("checkbox", { name: `Select: ${ACCEPTED[0].title}` }));
    fireEvent.click(screen.getByRole("button", { name: "Plan into a sprint" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "Sprint 56: engine truthfulnessActive",
      "Sprint 57: nextPlanned",
      "A new sprint",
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
    routes[backlogUrl()] = backlogPayload([FILED, ACCEPTED[1]]);
    planChoice(/^Sprint 57/);

    expect(await screen.findByText("2 tasks planned into Sprint 57: next.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog/plan")[0].body).toEqual({
      task_ids: ["task-a", "task-c"],
      sprint_id: "sprint-57",
    });
    // The header, and the two tasks that were not planned.
    await waitFor(() => expect(within(backlogSection()).getAllByRole("row")).toHaveLength(3));
    expect(within(backlogSection()).queryByRole("link", { name: ACCEPTED[0].title })).toBeNull();
    expect(screen.queryByRole("button", { name: "Plan into a sprint" })).toBeNull();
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
    planChoice(/^Sprint 56/);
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
    planChoice("A new sprint");

    const dialog = await screen.findByRole("dialog", { name: "Plan into a new sprint" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create sprint and plan" }));
    expect(within(dialog).getByText("A sprint needs a title.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog/plan")).toHaveLength(0);

    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Sprint 58: more" } });
    fireEvent.change(within(dialog).getByLabelText("Goal (optional)"), { target: { value: "Finish the backlog." } });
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
    planChoice("A new sprint");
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
    fireEvent.change(within(dialog).getByLabelText("Description (optional)"), { target: { value: "It fails once." } });
    fireEvent.change(within(dialog).getByLabelText("Acceptance criteria (optional)"), { target: { value: "It retries." } });
    fireEvent.change(within(dialog).getByLabelText("Documents it rests on (optional)"), {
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
});

describe("a task opened beside the list", () => {
  const FULL = backlogTask("task-full", "Name the runner in the log", "accepted", {
    task_key: "FOR-31",
    task_type: "docs",
    priority: 70,
    description: "The log says only **which** step ran.",
    acceptance_criteria: "- The log names the runner\n- It names the machine\n",
    rests_on: [{ path: "docs/guide/logs.md", heading: "Runner" }],
    labels: ["security"],
    created_by: "agent:code_reviewer",
    responsible: { id: "person-ana", login: "ana", name: "Ana Example" },
    filed_from: { task_id: "t-9", task_key: "FOR-9", title: "The runner" },
    carried_from: { id: "sprint-56", title: "Sprint 56" },
    findings: [{ id: "f-1", finding_key: "FOR-F1", title: "No runner" }],
  });
  const FULL_ROUTES = () => backlogRoutes([FULL, ACCEPTED[2]]);

  it("shows all that is known of it, and the address names it", async () => {
    await renderBacklog(FULL_ROUTES());
    expect(screen.queryByRole("complementary", { name: "The opened task" })).toBeNull();
    const steps = window.history.length;
    fireEvent.click(screen.getByRole("link", { name: FULL.title }));
    expect(search()).toBe("?task=FOR-31");
    expect(window.history.length).toBe(steps + 1);
    const panel = opened();
    expect(panel).toHaveFocus();
    expect(within(panel).getByText("which")).toBeInTheDocument();
    expect(within(within(panel).getByRole("region", { name: "Acceptance criteria 2" })).getAllByRole("listitem")).toHaveLength(2);
    // All of it is one block, with its buttons last.
    const block = within(panel).getByRole("region", { name: "FOR-31" });
    expect(panel.querySelectorAll(".section")).toHaveLength(1);
    expect(block.lastElementChild).toContainElement(within(panel).getByRole("button", { name: "Actions for FOR-31" }));
    const facts = within(panel).getByText("Priority").closest("dl");
    for (const words of ["Docs", "70", "security", "Ana Example", "docs/guide/logs.md#Runner"]) {
      expect(within(facts).getByText(words)).toBeInTheDocument();
    }
    expect(facts).toHaveTextContent("Code reviewerFiled while working on FOR-9");
    expect(within(facts).getByRole("link", { name: "FOR-9" })).toHaveAttribute("href", "/dashboard/tasks/t-9");
    expect(within(facts).getByRole("link", { name: "FOR-F1" })).toHaveAttribute("href", "/dashboard/projects/foreman/findings?finding=FOR-F1");
    expect(within(facts).getByRole("link", { name: "Sprint 56" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    fireEvent.click(within(panel).getByRole("button", { name: "Actions for FOR-31" }));
    expect(screen.getByRole("menuitem", { name: "Open task" })).toHaveAttribute("href", "/dashboard/tasks/task-full");
  });

  it("is closed by Escape, by its button and by going back, and its row has the focus again", async () => {
    await renderBacklog(FULL_ROUTES());
    const row = () => screen.getByRole("link", { name: FULL.title });
    fireEvent.click(row());
    fireEvent.keyDown(opened(), { key: "Escape" });
    expect(screen.queryByRole("complementary", { name: "The opened task" })).toBeNull();
    expect(row()).toHaveFocus();
    expect(search()).toBe("");

    fireEvent.click(row());
    fireEvent.click(within(opened()).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("complementary", { name: "The opened task" })).toBeNull();

    // Another one takes the opened one's place: going back leads to the list from either.
    fireEvent.click(row());
    const steps = window.history.length;
    fireEvent.click(screen.getByRole("link", { name: ACCEPTED[2].title }));
    expect(window.history.length).toBe(steps);
    act(() => window.history.back());
    await waitFor(() => expect(screen.queryByRole("complementary", { name: "The opened task" })).toBeNull());
  });

  it("plans the opened task alone, whatever is selected", async () => {
    const routes = FULL_ROUTES();
    routes["POST /api/v1/projects/foreman/backlog/plan"] = { sprint: { id: "sprint-57" }, created_sprint: false, task_ids: ["task-full"] };
    const { fetchImpl } = await renderBacklog(routes, `${PATH}?task=FOR-31`);
    fireEvent.click(screen.getByRole("checkbox", { name: `Select: ${ACCEPTED[2].title}` }));
    fireEvent.click(within(opened()).getByRole("button", { name: "Plan FOR-31" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: /^Sprint 57/ }));
    expect(await screen.findByText("1 task planned into Sprint 57: next.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/backlog/plan")[0].body).toEqual({ task_ids: ["task-full"], sprint_id: "sprint-57" });
    expect(screen.queryByRole("complementary", { name: "The opened task" })).toBeNull();
    expect(screen.getByText("1 selected")).toBeInTheDocument();
  });

  it("edits it in place", async () => {
    const routes = FULL_ROUTES();
    routes["PATCH /api/v1/tasks/task-full"] = { id: "task-full" };
    const { fetchImpl } = await renderBacklog(routes, `${PATH}?task=FOR-31`);
    fireEvent.click(within(opened()).getByRole("button", { name: "Edit FOR-31" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Name the runner" } });
    fireEvent.click(within(dialog).getByRole("button", { name: /^Save/ }));
    expect(await screen.findByText("Saved FOR-31.")).toBeInTheDocument();
    expect(calls(fetchImpl, "PATCH", "/api/v1/tasks/task-full")[0].body).toEqual({ title: "Name the runner" });
  });

  it("asks for one that this page of the list does not have, and says when it is not in the backlog", async () => {
    const routes = backlogRoutes();
    const asked = (key) => `GET /api/v1/projects/foreman/backlog?status=filed&status=accepted&status=declined&q=${key}`;
    routes[asked("FOR-31")] = { ...backlogPayload([{ ...FULL, state: "declined" }]) };
    routes[asked("FOR-32")] = backlogPayload([]);
    const { unmount } = await renderBacklog(routes, `${PATH}?task=FOR-31`);
    expect(await within(opened()).findByText("Declined")).toBeInTheDocument();
    expect(within(opened()).queryByRole("button", { name: "Plan FOR-31" })).toBeNull();
    unmount();
    await renderBacklog(routes, `${PATH}?task=FOR-32`);
    expect(await within(opened()).findByText(/It is not in the backlog/)).toBeInTheDocument();
    expect(within(opened()).getByRole("link", { name: "Open FOR-32" })).toHaveAttribute("href", "/dashboard/FOR-32");
  });
});

describe("the backlog page", () => {
  it("is a page of its own below the project: its own title, its own entry in the bar, no project tabs", async () => {
    await renderBacklog();
    expect(screen.getByRole("heading", { level: 1, name: "Backlog" })).toBeInTheDocument();
    const bar = await screen.findByRole("navigation", { name: "Foreman" });
    expect(within(bar).getByRole("link", { name: /^Backlog/ })).toHaveAttribute("aria-current", "page");
    expect(screen.queryByRole("navigation", { name: "Project" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Engine" })).toBeNull();
  });
});
