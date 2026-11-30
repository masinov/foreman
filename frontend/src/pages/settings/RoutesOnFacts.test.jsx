import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp } from "../../testing/fakeApi";
import { DEFINITIONS_URL, definitionsPayload, PLANNED, settingsRoutes, VOCABULARY } from "../../testing/settingsFixture";
import { factWords, routeWords, shortFactWords, shortRouteWords, whenWords } from "./workflowWords";

const WORKFLOW = "/dashboard/projects/foreman/settings/workflow";
const WORKFLOW_PUT = "/api/v1/projects/foreman/workflows/development_planned";

const sent = (fetchImpl, method) => fetchImpl.calls.filter((call) => call.method === method);

// The owner (2026-11-30): the planned workflow's first step, Route, showed
// "_builtin:route" and was connected to nothing, then later showed overly
// verbose graph labels, an unexplained colour code, and locked out editing
// with a read-only duplicate list. Routes chosen by facts (ADR-0041) now have
// concise graph labels, a legend, and full editing controls in the form.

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

  it("provides compact labels for the workflow graph", () => {
    expect(shortFactWords("no_criteria")).toBe("no criteria");
    expect(shortFactWords("not:planned")).toBe("not planned");
    expect(shortFactWords("label:unclear")).toBe("labelled unclear");
    expect(shortFactWords("frozen_touched")).toBe("frozen file changed");
    expect(shortRouteWords("_builtin:route", { outcome: "go", when: ["label:unclear", "not:planned"] })).toBe(
      "labelled unclear & not planned",
    );
    expect(shortRouteWords("_builtin:route", { outcome: "go", when: [] })).toBe("otherwise");
    expect(shortRouteWords("developer", { outcome: "done", when: ["frozen_touched"] })).toBe("frozen file changed");
  });
});

describe("a workflow with routes chosen by facts", () => {
  async function render() {
    const fetchImpl = createFakeFetch(settingsRoutes({ workflow: PLANNED, workflows: [PLANNED] }));
    renderApp(WORKFLOW, fetchImpl);
    const table = await screen.findByRole("table", { name: "Steps of the workflow" });
    return { fetchImpl, table };
  }

  it("names the routing step and says where each route goes in the Workflow tab", async () => {
    const { table } = await render();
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

  it("draws concise labels with a legend and lets the user edit conditions, steps, and destinations", async () => {
    const { fetchImpl } = await render();
    await waitFor(() => expect(screen.getByRole("button", { name: "Edit steps" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const dialog = await screen.findByRole("dialog", { name: "Planned Development" });
    const graph = within(dialog).getByRole("group", { name: "Steps" });

    expect(graph).not.toHaveTextContent("_builtin:route");
    expect(graph).toHaveTextContent("Foreman");
    // Concise labels on Route and Develop without verbose prose.
    expect(graph).toHaveTextContent("no criteria, labelled unclear & not planned ↓ 2");
    expect(graph).toHaveTextContent("otherwise ↪ 3");
    expect(graph).toHaveTextContent("frozen file changed ↩ 2");
    expect(graph.querySelectorAll(".wf-graph__line").length).toBeGreaterThan(0);

    // Two arrowheads arriving at Develop (skip-ahead + send-back) sit at distinct Y positions so neither hides the other.
    const arrows = [...graph.querySelectorAll(".wf-graph__line .wf-graph__arrow")].map((el) => el.getAttribute("d"));
    expect(new Set(arrows).size).toBe(arrows.length);

    // Legend explains all three edge kinds present in Planned Development.
    const legend = within(graph).getByLabelText("Graph legend");
    expect(legend).toHaveTextContent("Next step");
    expect(legend).toHaveTextContent("Skip ahead");
    expect(legend).toHaveTextContent("Send back");

    // Full editing controls are enabled (no read-only notice or lockout).
    expect(within(dialog).queryByRole("note")).toBeNull();
    expect(within(dialog).getByRole("button", { name: "Add a step" })).toBeEnabled();
    expect(within(dialog).getByLabelText("Name of step 1")).toHaveValue("Route");
    expect(within(dialog).getByLabelText("Who does Route")).toHaveValue("_builtin:route");
    expect(within(dialog).getByRole("button", { name: "Move Route down" })).toBeEnabled();
    expect(within(dialog).getByRole("button", { name: "Remove Route" })).toBeEnabled();

    // Project labels are offered as clean names in the dropdown, with the selected description shown underneath.
    const labelSelect = within(dialog).getByLabelText("Condition 2 fact 1 label");
    expect(labelSelect.tagName).toBe("SELECT");
    expect(within(labelSelect).getByRole("option", { selected: true })).toHaveTextContent("unclear");
    expect(dialog).toHaveTextContent("needs planning before it is built");

    // Switch condition 2's label from "unclear" to "docs" and verify graph updates live.
    fireEvent.change(labelSelect, { target: { value: "docs" } });
    expect(graph).toHaveTextContent("labelled docs & not planned ↓ 2");
    expect(dialog).toHaveTextContent("documentation-only change");

    // Save sends ordered routes with when facts and preserves Plan's carry_output.
    fetchImpl.routes[`PUT ${WORKFLOW_PUT}`] = definitionsPayload({ workflows: [PLANNED], current: PLANNED.id });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    const { fields } = sent(fetchImpl, "PUT")[0].body;
    const routeStep = fields.steps.find((step) => step.id === "route");
    expect(routeStep.routes).toEqual([
      { outcome: "go", to: "plan", when: ["no_criteria"], carry_output: false },
      { outcome: "go", to: "plan", when: ["label:docs", "not:planned"], carry_output: false },
      { outcome: "go", to: "develop", when: [], carry_output: false },
    ]);
    const planStep = fields.steps.find((step) => step.id === "plan");
    expect(planStep.routes).toEqual([{ outcome: "done", to: "develop", when: [], carry_output: true }]);
    const devStep = fields.steps.find((step) => step.id === "develop");
    expect(devStep.routes).toEqual([
      { outcome: "done", to: "plan", when: ["frozen_touched"], carry_output: false },
      { outcome: "done", to: "test", when: [], carry_output: false },
    ]);
  });

  it("lets the user add, reorder, and remove conditional rules on a step", async () => {
    await render();
    await waitFor(() => expect(screen.getByRole("button", { name: "Edit steps" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const dialog = await screen.findByRole("dialog", { name: "Planned Development" });
    const graph = within(dialog).getByRole("group", { name: "Steps" });

    // Select Develop (step 3) and inspect its editable frozen_touched rule.
    fireEvent.click(within(graph).getByRole("button", { name: "Step 3: Develop" }));
    expect(within(dialog).getByLabelText("Condition 1 fact 1")).toHaveValue("frozen_touched");
    expect(within(dialog).getByLabelText("Develop: when it says it is done otherwise")).toHaveValue("_next");

    // Remove the condition — Develop returns to the clean simple dropdown view.
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove condition 1" }));
    expect(within(dialog).queryByLabelText("Condition 1 fact 1")).toBeNull();
    expect(graph).not.toHaveTextContent("frozen file changed");

    // Add a new condition back.
    fireEvent.click(within(dialog).getByRole("button", { name: "Add condition" }));
    expect(within(dialog).getByLabelText("Condition 1 fact 1")).toHaveValue("frozen_touched");
  });

  it("shows a single configured label as static text instead of a one-option dropdown", async () => {
    const routes = settingsRoutes({ workflow: PLANNED, workflows: [PLANNED] });
    routes[DEFINITIONS_URL] = {
      ...definitionsPayload({ workflows: [PLANNED], current: PLANNED.id }),
      vocabulary: {
        ...VOCABULARY,
        labels: [{ name: "unclear", description: "needs planning before it is built" }],
      },
    };
    renderApp(WORKFLOW, createFakeFetch(routes));
    await screen.findByRole("table", { name: "Steps of the workflow" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Edit steps" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const dialog = await screen.findByRole("dialog", { name: "Planned Development" });

    expect(within(dialog).queryByLabelText("Condition 2 fact 1 label")).toBeNull();
    expect(dialog).toHaveTextContent("unclear");
    expect(dialog).toHaveTextContent("needs planning before it is built");
  });
});
