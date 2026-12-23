import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp } from "../../testing/fakeApi";
import { SPRINT_URL, sprintPayload, sprintRoutes, taskPayload, TASKS } from "../../testing/sprintFixture";
import { sprintWorkflowPayload } from "../../testing/workflowFixture";

const PATH = "/dashboard/sprints/sprint-56/checks";
const URL = "GET /api/v1/sprints/sprint-56/workflow";

async function open(payload = sprintWorkflowPayload(), routes = {}) {
  const fetchImpl = createFakeFetch({ ...sprintRoutes(), [URL]: payload, ...routes });
  renderApp(PATH, fetchImpl);
  return { fetchImpl, svg: await screen.findByRole("img", { name: /The sprint's workflow sprint_checked/ }) };
}

describe("a sprint's Checks and releases", () => {
  it("is a tab of the sprint's page, reached by a link", async () => {
    renderApp("/dashboard/sprints/sprint-56", createFakeFetch({ ...sprintRoutes(), [URL]: sprintWorkflowPayload() }));
    const tabs = await screen.findByRole("navigation", { name: "Sprint" });
    fireEvent.click(within(tabs).getByRole("link", { name: "Checks and releases" }));
    await screen.findByRole("img", { name: /The sprint's workflow/ });
    expect(window.location.pathname).toBe(PATH);
    expect(within(screen.getByRole("navigation", { name: "Sprint" })).getByRole("link", { current: "page" })).toHaveTextContent("Checks and releases");
  });

  it("draws its workflow, the way it has gone and where it is now", async () => {
    const { svg } = await open();
    const tasks = svg.querySelector('[data-step="tasks"]');
    expect(tasks).toHaveTextContent("tasks · 1 of 5 done");
    expect(tasks).toHaveTextContent("now · visit 2");
    expect(svg.querySelector('[data-step="fix"]')).toHaveTextContent("creates tasks · 1 created");
    expect(svg.querySelector('[data-edge="check>fix"]')).toHaveClass("wf-edge--taken");
    expect(svg.querySelector('[data-edge="check>finish"]')).not.toHaveClass("wf-edge--taken");
    expect(screen.getByText("Tasks, visit 2 · after Fix: created")).toBeInTheDocument();
    expect(screen.getByText(/Check: at most 3 visits/)).toBeInTheDocument();
  });

  it("lists its visits as a timeline, the open one with the tasks it is on", async () => {
    await open();
    const visits = screen.getByRole("list", { name: "Its visits" });
    const rows = within(visits).getAllByRole("listitem").filter((row) => row.classList.contains("timeline__row"));
    expect(rows.map((row) => within(row).getByRole("heading", { level: 3 }).textContent)).toEqual(["1 · Tasks", "2 · Check", "3 · Fix", "4 · Tasks · now"]);
    expect(rows[0]).toHaveTextContent("every task of the sprint is done or cancelled");
    expect(rows[1]).toHaveTextContent("1 of 1,438 tests failed");
    expect(within(rows[2]).getByRole("link", { name: "FOR-17" })).toHaveAttribute("href", "/dashboard/tasks/t-q1");
    expect(visits.querySelectorAll('[aria-current="step"]')).toHaveLength(1);
    expect(rows[3]).toHaveAttribute("aria-current", "step");
    const on = within(rows[3]).getByRole("list", { name: "Tasks it is on" });
    expect(within(on).getAllByRole("link").map((link) => link.textContent)).toEqual(["FOR-14 Title of FOR-14", "FOR-13 Title of FOR-13"]);
    expect(within(rows[3]).getByRole("link", { name: "2 tasks still to run" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    // No run of a sprint has a page of its own.
    expect(within(visits).queryByRole("link", { name: /In Activity/ })).toBeNull();
  });

  it("shows the fix task with the failure it carries, and leaves who let it in unsaid", async () => {
    await open();
    const section = screen.getByRole("region", { name: "The fix task the check created" });
    expect(section).toHaveTextContent("pytest -q · exit 1 · at e81d4c0");
    expect(section).toHaveTextContent("FAILED test_heartbeat_expiry");
    expect(section).toHaveTextContent("FOR-10, FOR-9 · it had not passed in this sprint");
    expect(within(section).getByRole("link", { name: "FOR-10" })).toHaveAttribute("href", "/dashboard/tasks/t-done");
    expect(within(section).queryByRole("link", { name: "FOR-9" })).toBeNull();
    expect(section).toHaveTextContent("Not said by the engine");
  });

  it("says the same in a table, the current step marked", async () => {
    await open();
    const table = screen.getByRole("table", { name: "Steps of the workflow" });
    expect(table.querySelector('[aria-current="step"]')).toHaveTextContent("Tasks · now");
    expect(within(table).getByRole("row", { name: /^Check/ })).toHaveTextContent("1 visit");
    expect(within(table).getByRole("row", { name: /^Fix/ })).toHaveTextContent("at most 2 tasks");
  });

  it("shows a planned sprint the workflow it would start with, and no visits", async () => {
    await open(sprintWorkflowPayload({ instance: null, step: null, visits: {}, entries: [] }), { [SPRINT_URL]: sprintPayload({ status: "planned", started_at: null }) });
    expect(screen.getByText("Not started")).toBeInTheDocument();
    expect(screen.getByText(/the one it would start with now/)).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Its visits" })).toBeNull();
    expect(document.querySelector(".wf-edge--taken")).toBeNull();
  });

  it("names the tasks that run in the drawing", async () => {
    const running = [taskPayload("t-a", "FOR-30", "in_progress", { workflow_current_step: "test", step_running: true }), ...TASKS];
    const { svg } = await open(undefined, { "GET /api/v1/sprints/sprint-56/tasks": { tasks: running } });
    await waitFor(() => expect(svg.querySelector('[data-step="tasks"]')).toHaveTextContent("running FOR-30"));
  });
});
