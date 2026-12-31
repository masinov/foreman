import { act, fireEvent, screen, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { settingsRoutes } from "../../testing/settingsFixture";
import { TASK_ID } from "../../testing/taskFixture";
import { move, storyEntries, TIMELINE_URL, timelinePayload, visit, visitRun } from "../../testing/timelineFixture";
import { CONDITIONAL } from "../../testing/workflowFixture";

const PATH = "/dashboard/projects/foreman/settings/workflow";
const TASK_WORKFLOW_URL = `GET /api/v1/tasks/${TASK_ID}/workflow`;

const TASKS = {
  sprints: [{ id: "s1", title: "Sprint 55" }, { id: "s2", title: "Sprint 56" }],
  tasks: [
    { id: "t-old", key: "FOR-2", sprint_id: "s1", status: "done", workflow_current_step: "done" },
    { id: TASK_ID, key: "FOR-14", sprint_id: "s2", status: "done", workflow_current_step: "done" },
    { id: "t-new", key: "FOR-20", sprint_id: "s2", status: "todo", workflow_current_step: null },
  ],
};

function routes({ workflow = CONDITIONAL, entries = storyEntries(), instance = { id: "wfi-1" }, timeline = {} } = {}) {
  return {
    ...settingsRoutes({ workflow: CONDITIONAL }),
    "GET /api/v1/projects/foreman/tasks": TASKS,
    [TASK_WORKFLOW_URL]: { task: { id: TASK_ID, task_key: "FOR-14", title: "Skip a leased tree", status: "done" }, instance, workflow },
    [TIMELINE_URL]: timelinePayload(entries, timeline),
  };
}

const drawn = () => screen.findByRole("img", { name: /with the path of FOR-14/ });
const step = (svg, id) => svg.querySelector(`[data-step="${id}"]`);
const edge = (svg, id) => svg.querySelector(`[data-edge="${id}"]`);
const stepsTable = () => screen.getByRole("table", { name: "Steps of the workflow" });

describe("a task's path over the workflow", () => {
  it("draws the workflow alone until a task is chosen", async () => {
    renderApp(PATH, createFakeFetch(routes()));
    const svg = await screen.findByRole("img", { name: "The workflow development" });
    expect(step(svg, "test")).toHaveTextContent("Tests");
    expect(svg).toHaveTextContent(/passed, when it changed\s*files in\s*security/);
    expect(svg.querySelector(".wf-edge--taken")).toBeNull();
    expect(within(stepsTable()).queryByRole("columnheader", { name: /did/ })).toBeNull();
    // The frame scrolls, so the keyboard reaches it.
    expect(svg.parentElement).toHaveAttribute("tabindex", "0");
  });

  it("offers the tasks that started, by sprint, and lays the chosen one's path without moving the reader", async () => {
    const scrolled = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    renderApp(PATH, createFakeFetch(routes()));
    const choice = await screen.findByLabelText("Show a task's path");
    await within(choice).findByRole("option", { name: "FOR-14, done" });
    expect(within(choice).getAllByRole("option").map((option) => option.textContent)).toEqual(["Show a task's path", "FOR-14, done", "FOR-2, done"]);
    scrolled.mockClear();
    choice.focus();
    fireEvent.change(choice, { target: { value: TASK_ID } });
    await drawn();
    expect(window.location.search).toBe(`?task=${TASK_ID}`);
    expect(screen.getByLabelText("Show a task's path")).toBe(choice);
    expect(choice).toHaveFocus();
    expect(scrolled).not.toHaveBeenCalled();
    // Back takes it off again.
    act(() => window.history.back());
    await screen.findByRole("img", { name: "The workflow development" });
    expect(choice).toHaveValue("");
    scrolled.mockRestore();
  });

  it("tells visits, an override and a passed-over step apart in words as well as in the drawing", async () => {
    renderApp(`${PATH}?task=${TASK_ID}`, createFakeFetch(routes()));
    const svg = await drawn();
    expect(step(svg, "develop").querySelector(".wf-node__count")).toHaveTextContent("2");
    expect(step(svg, "security_review")).toHaveTextContent("passed over");
    expect(step(svg, "security_review")).toHaveClass("wf-node--over");
    expect(edge(svg, "review>merge_approval")).toHaveClass("wf-edge--override");
    expect(edge(svg, "test>develop")).toHaveClass("wf-edge--taken");
    expect(edge(svg, "test>security_review")).not.toHaveClass("wf-edge--taken");
    expect(svg).toHaveTextContent("override");
    const legend = screen.getByRole("list", { name: "What the drawing's marks mean" });
    expect(legend).toHaveTextContent("the path FOR-14 took");
    expect(legend).toHaveTextContent("a move made by an override");
    expect(legend).toHaveTextContent("a step passed over on a condition");

    expect(within(stepsTable()).getByRole("columnheader", { name: "What FOR-14 did" })).toBeInTheDocument();
    expect(within(stepsTable()).getByRole("row", { name: /^Develop/ })).toHaveTextContent("2 visits");
    expect(within(stepsTable()).getByRole("row", { name: /^Security review/ })).toHaveTextContent("passed over: it runs when");
    expect(within(stepsTable()).getByRole("row", { name: /^Review/ })).toHaveTextContent("a person's override moved it on to Merge approval");
    expect(screen.getByRole("link", { name: "Open its timeline" })).toHaveAttribute("href", `/dashboard/tasks/${TASK_ID}/timeline`);
    expect(stepsTable().querySelector("[aria-current]")).toBeNull();
  });

  it("changes nothing outside the workflow's own block, which has its steps, its merge's needs and its roles", async () => {
    const another = { ...CONDITIONAL, id: "light", name: "Light", digest: "0ld1234ffff" };
    renderApp(PATH, createFakeFetch(routes({ workflow: another })));
    const choice = await screen.findByLabelText("Show a task's path");
    await within(choice).findByRole("option", { name: "FOR-14, done" });
    const own = choice.closest(".section");
    expect(within(own).getAllByRole("heading").map((heading) => heading.textContent)).toEqual([
      expect.stringMatching(/^Standard Development/), "Steps", "What the merge requires", "Roles in this workflow",
    ]);
    const others = () => [...document.querySelectorAll("main .section")].filter((block) => !block.contains(choice)).map((block) => block.textContent);
    const before = others();
    expect(before).toEqual([expect.stringContaining("Which workflow is used")]);
    fireEvent.change(choice, { target: { value: TASK_ID } });
    await drawn();
    expect(within(own).getAllByRole("heading")[0]).toHaveTextContent("Light");
    expect(others()).toEqual(before);
  });

  it("marks where the task is now", async () => {
    const entries = [
      visit("develop", 1, { runs: [visitRun("r1", "developer")], move_out: move("develop", "test", "done") }),
      visit("test", 1, { runs: [visitRun("r2", "_builtin:run_tests")], open: true, ended_at: null }),
    ];
    renderApp(`${PATH}?task=${TASK_ID}`, createFakeFetch(routes({ entries })));
    const svg = await drawn();
    expect(step(svg, "test")).toHaveTextContent("now, visit 1");
    const current = stepsTable().querySelectorAll('[aria-current="step"]');
    expect(current).toHaveLength(1);
    expect(current[0]).toHaveTextContent("Test now");
  });

  it("shows the override that restarted a parked task over the step it led to, in the key and in the table", async () => {
    const byPerson = { made_by: "override", actor: "mia", reason: "The check is noise." };
    const entries = [
      visit("merge", 1, { runs: [visitRun("r1", "_builtin:merge")], move_out: move("merge", null, "blocked") }),
      { kind: "move", ...move(null, null, "waive", byPerson) },
      { kind: "move", ...move(null, "merge", "move", byPerson) },
      visit("merge", 2, { runs: [visitRun("r2", "_builtin:merge")], move_out: move("merge", "done", "success") }),
    ];
    renderApp(`${PATH}?task=${TASK_ID}`, createFakeFetch(routes({ entries })));
    const svg = await drawn();
    expect(step(svg, "merge")).toHaveTextContent("put here by an override");
    const legend = screen.getByRole("list", { name: "What the drawing's marks mean" });
    expect(legend).toHaveTextContent("an override named over a step");
    expect(legend).toHaveTextContent("1 override by a person while it was at no step, so not drawn: waive");
    expect(within(stepsTable()).getByRole("row", { name: /^Merge 2 visits/ })).toHaveTextContent("a person's override put it here");
  });

  it("draws the version the task started with, says so, and does not offer to edit it", async () => {
    const older = { ...CONDITIONAL, digest: "0ld1234ffff", steps: CONDITIONAL.steps.filter((item) => item.id !== "security_review"), transitions: CONDITIONAL.transitions.filter((item) => item.from !== "security_review" && item.to !== "security_review") };
    renderApp(`${PATH}?task=${TASK_ID}`, createFakeFetch(routes({ workflow: older })));
    const svg = await drawn();
    expect(step(svg, "security_review")).toBeNull();
    expect(screen.getByText(/It started with another version/)).toHaveTextContent("0ld1234, which is drawn here; the project's is 60d7715 now.");
    expect(screen.queryByRole("button", { name: "Edit steps" })).toBeNull();
  });

  it("keeps the project's workflow when the path cannot be read, and refuses another project's task", async () => {
    const failing = { ...routes(), [TASK_WORKFLOW_URL]: reply(404, { error: "Task not found: x", code: "not_found" }) };
    const first = renderApp(`${PATH}?task=${TASK_ID}`, createFakeFetch(failing));
    expect(await screen.findByRole("alert")).toHaveTextContent("The task's path could not be shown. Task not found: x");
    expect(screen.getByRole("img", { name: "The workflow development" })).toBeInTheDocument();
    first.unmount();

    const other = timelinePayload(storyEntries());
    other.task = { ...other.task, project_id: "other" };
    renderApp(`${PATH}?task=${TASK_ID}`, createFakeFetch({ ...routes(), [TIMELINE_URL]: other }));
    expect(await screen.findByRole("alert")).toHaveTextContent("not one of this project's");
  });

  it("says which rule chooses, how many tasks keep another version, and leads to the active sprint's own workflow", async () => {
    const answers = {
      ...routes(),
      ...settingsRoutes({
        workflow: { ...CONDITIONAL, tasks_on_other_versions: 2 },
        effective: { workflow_rules: [{ types: ["docs"], labels: ["quick"], workflow: "light" }], sprint_workflow: "sprint_checked" },
      }),
    };
    renderApp(PATH, createFakeFetch(answers));
    await screen.findByRole("img", { name: "The workflow development" });
    expect(screen.getByText(/2 open tasks started with another version and keep it/)).toBeInTheDocument();
    expect(screen.getByText("Type docs, label quick: light. Otherwise development.")).toBeInTheDocument();
    expect(await screen.findByRole("link", { name: "where the active sprint is in its own" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56/checks");
  });
});
