import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp } from "../../testing/fakeApi";
import { PLANNED, settingsRoutes } from "../../testing/settingsFixture";
import { factWords, routeWords, whenWords } from "./workflowWords";

const WORKFLOW = "/dashboard/projects/foreman/settings/workflow";

// The owner (2026-11-30): the planned workflow's first step, Route, showed
// "_builtin:route" and was connected to nothing, in the Workflow tab and in
// its editor's graph. A routing step chooses where a task goes from the
// task's facts (ADR-0041); those routes are said in words, and drawn.

describe("the words for a route chosen by facts", () => {
  it("says each fact, and its negation, as a clause", () => {
    expect(factWords("no_criteria")).toBe("the task has no criteria");
    expect(factWords("not:planned")).toBe("it was not planned yet");
    expect(factWords("label:unclear")).toBe("it is labelled unclear");
    expect(factWords("frozen_touched")).toBe("a frozen file was changed");
    expect(factWords("changed_only:docs,tests")).toBe("it changed only files in docs or tests");
    expect(whenWords(["label:unclear", "not:planned"])).toBe("it is labelled unclear and it was not planned yet");
  });

  it("says a routing step's routes by their facts, and the one without any as otherwise", () => {
    expect(routeWords("_builtin:route", { outcome: "go", when: ["no_criteria"] })).toBe("if the task has no criteria");
    expect(routeWords("_builtin:route", { outcome: "go", when: [] })).toBe("otherwise");
    expect(routeWords("developer", { outcome: "done", when: ["frozen_touched"] })).toBe(
      "it reports the work done and a frozen file was changed",
    );
  });
});

describe("a workflow with routes chosen by facts", () => {
  async function render() {
    const fetchImpl = createFakeFetch(settingsRoutes({ workflow: PLANNED, workflows: [PLANNED] }));
    renderApp(WORKFLOW, fetchImpl);
    return screen.findByRole("table", { name: "Steps of the workflow" });
  }

  it("names the routing step and says where each route goes in the Workflow tab", async () => {
    const table = await render();
    const route = within(table).getAllByRole("row")[1];
    const cells = within(route).getAllByRole("cell").map((cell) => cell.textContent);
    expect(cells[0]).toBe("Route");
    expect(cells[1]).toBe("Foreman");
    expect(cells[2]).toBe("chooses the next step from the task's facts; no agent runs");
    expect(cells[3]).toBe(
      "If the task has no criteria: Plan; If it is labelled unclear and it was not planned yet: Plan; Otherwise: Develop",
    );
    expect(table).not.toHaveTextContent("_builtin:route");
    expect(table).not.toHaveTextContent("its outcome is go");
    // Develop back to Plan is said with the fact that chooses it.
    const develop = within(table).getAllByRole("row")[3];
    expect(develop).toHaveTextContent("If it reports the work done and a frozen file was changed: back to Plan");
  });

  it("draws every route of the routing step in the editor's graph, and says the form cannot change them", async () => {
    await render();
    await waitFor(() => expect(screen.getByRole("button", { name: "Edit steps" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const dialog = await screen.findByRole("dialog", { name: "Planned Development" });
    const graph = within(dialog).getByRole("group", { name: "Steps" });
    expect(graph).not.toHaveTextContent("_builtin:route");
    expect(graph).toHaveTextContent("Foreman, from the task's facts");
    // Route goes down to Plan (step 2) on its facts, and ahead to Develop (3) otherwise.
    expect(graph).toHaveTextContent("if the task has no criteria, if it is labelled unclear and it was not planned yet ↓ 2");
    expect(graph).toHaveTextContent("otherwise ↪ 3");
    expect(graph).toHaveTextContent("it reports the work done and a frozen file was changed ↩ 2");
    expect(graph.querySelectorAll(".wf-graph__line").length).toBeGreaterThan(0);
    expect(within(dialog).getByRole("note")).toHaveTextContent("this form cannot change them");
    expect(within(dialog).queryByRole("button", { name: "Add a step" })).toBeNull();
    // The step beside the graph lists its routes in words.
    const step = within(dialog).getByRole("group", { name: "Step 1" });
    expect(step).toHaveTextContent("Done by Foreman, from the task's facts");
    expect(step).toHaveTextContent("if the task has no criteria: Plan");
    expect(step).toHaveTextContent("otherwise: Develop");
  });
});
