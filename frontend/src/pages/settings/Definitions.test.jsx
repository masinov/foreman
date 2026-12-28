import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { definitionsPayload, DEFINITIONS_URL, editableRole, settingsRoutes } from "../../testing/settingsFixture";

const ROLES = "/dashboard/projects/foreman/settings/roles";
const WORKFLOW = "/dashboard/projects/foreman/settings/workflow";
const ROLE_URL = "/api/v1/projects/foreman/roles";
const WORKFLOW_URL = "/api/v1/projects/foreman/workflows";

const sent = (fetchImpl, method) => fetchImpl.calls.filter((call) => call.method === method);

async function renderRoles(routes = settingsRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  renderApp(ROLES, fetchImpl);
  await screen.findByRole("table", { name: "Roles" });
  return fetchImpl;
}

async function openRole(name = "Code Reviewer", routes) {
  const fetchImpl = await renderRoles(routes);
  fireEvent.click(screen.getByRole("button", { name: `Edit role ${name}` }));
  const dialog = await screen.findByRole("dialog", { name });
  return { fetchImpl, dialog };
}

describe("Roles tab", () => {
  it("lists each role with its model, tools, how it ends and where it is used", async () => {
    await renderRoles();
    const rows = within(screen.getByRole("table", { name: "Roles" }))
      .getAllByRole("row")
      .slice(1)
      .map((row) =>
        within(row)
          .getAllByRole("cell")
          .slice(0, 5)
          .map((cell) => cell.textContent),
      );
    expect(rows).toEqual([
      ["Developer", "Project default", "Every tool", "Says it is done", "Standard Development, Light Review"],
      ["Code Reviewer", "claude-sonnet-5-5", "Read, Grep, Glob", "Approve, deny or steer", "Standard Development"],
    ]);
  });

  it("says which roles the project changed or added, and a role with no tool", async () => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = definitionsPayload({
      roles: [
        editableRole({ origin: "changed" }),
        editableRole({ id: "judge", name: "Judge", origin: "own", tools: { every: false, chosen: [] }, used_by: [] }),
      ],
    });
    await renderRoles(routes);
    const table = screen.getByRole("table", { name: "Roles" });
    expect(within(table).getByText("changed for this project")).toBeInTheDocument();
    expect(within(table).getByText("this project's own")).toBeInTheDocument();
    expect(within(table).getByText("No tools")).toBeInTheDocument();
    expect(within(table).getByText("No workflow")).toBeInTheDocument();
  });
});

describe("Editing a role", () => {
  it("opens with the role's values", async () => {
    const { dialog } = await openRole();
    expect(within(dialog).getByLabelText("Name")).toHaveValue("Code Reviewer");
    expect(within(dialog).getByLabelText("Model")).toHaveValue("claude-sonnet-5-5");
    expect(within(dialog).getByLabelText("Every tool the agent program has")).not.toBeChecked();
    expect(within(dialog).getByLabelText("Read")).toBeChecked();
    expect(within(dialog).getByLabelText("Bash")).not.toBeChecked();
    expect(within(dialog).getByLabelText("Its run ends when")).toHaveValue("decides");
    expect(within(dialog).getByLabelText("Steer")).toBeChecked();
    expect(within(dialog).getByLabelText("Escalate")).not.toBeChecked();
    expect(within(dialog).getByLabelText("Time limit, minutes")).toHaveValue("10");
    expect(within(dialog).getByLabelText("Prompt").value).toContain("DENY: <reason>");
  });

  it("saves the form through the API and closes", async () => {
    const { fetchImpl, dialog } = await openRole();
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    fireEvent.change(within(dialog).getByLabelText("Model"), { target: { value: "claude-opus-5-5" } });
    fireEvent.click(within(dialog).getByLabelText("Bash"));
    fireEvent.click(within(dialog).getByLabelText("Steer"));
    fireEvent.change(within(dialog).getByLabelText("Time limit, minutes"), { target: { value: "20" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].url).toBe(`${ROLE_URL}/code_reviewer`);
    expect(sent(fetchImpl, "PUT")[0].body).toEqual({
      fields: {
        name: "Code Reviewer",
        description: "Reviews completed work and returns APPROVE, DENY, or STEER",
        models: ["claude-opus-5-5"],
        escalate_after: 2,
        tools: { every: false, chosen: ["Read", "Grep", "Glob", "Bash"] },
        ends: "decides",
        decisions: ["approve", "deny"],
        write_scope: null,
        timeout_minutes: 20,
        max_cost_usd: 5,
        prompt: "Review the change.\nAPPROVE\nDENY: <reason>\nSTEER: <what to do>",
      },
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("shows the API's refusal and keeps the form open", async () => {
    const { fetchImpl, dialog } = await openRole();
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = reply(400, {
      error: "Role 'code_reviewer' may decide ESCALATE but its prompt never says so.",
      code: "invalid_request",
    });
    fireEvent.click(within(dialog).getByLabelText("Escalate"));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("may decide ESCALATE but its prompt never says so");
    expect(within(dialog).getByLabelText("Escalate")).toBeChecked();
  });

  it("asks nothing of the API when the form is not complete", async () => {
    const { fetchImpl, dialog } = await openRole();
    for (const decision of ["Approve", "Deny", "Steer"]) fireEvent.click(within(dialog).getByLabelText(decision));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Tick at least one decision it may give.");
    expect(sent(fetchImpl, "PUT")).toHaveLength(0);
  });

  it("hides the tool list when it has every tool, and says so when it has none", async () => {
    const { dialog } = await openRole();
    for (const tool of ["Read", "Grep", "Glob"]) fireEvent.click(within(dialog).getByLabelText(tool));
    expect(within(dialog).getByText("With none ticked it has no tool at all.")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByLabelText("Every tool the agent program has"));
    expect(within(dialog).queryByLabelText("Read")).toBeNull();
  });

  it("saves the text as it is in the text view", async () => {
    const { fetchImpl, dialog } = await openRole();
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    fireEvent.click(within(dialog).getByRole("button", { name: "Edit as text" }));
    const box = within(dialog).getByLabelText("The role as TOML");
    expect(box).toHaveValue('[role]\nid = "code_reviewer"\n');
    fireEvent.change(box, { target: { value: '[role]\nid = "code_reviewer"\nname = "R"\n' } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].body).toEqual({ text: '[role]\nid = "code_reviewer"\nname = "R"\n' });
  });

  it("goes back to the shipped role after confirmation when the project had changed it", async () => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = definitionsPayload({ roles: [editableRole({ origin: "changed" })] });
    const { fetchImpl, dialog } = await openRole("Code Reviewer", routes);
    fetchImpl.routes[`DELETE ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    fireEvent.click(within(dialog).getByRole("button", { name: "Back to the default role" }));
    expect(sent(fetchImpl, "DELETE")).toHaveLength(0);
    const confirm = screen.getByRole("dialog", { name: "Back to the default role" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Restore role" }));

    await waitFor(() => expect(sent(fetchImpl, "DELETE")).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("offers no way back for a role as shipped", async () => {
    const { dialog } = await openRole();
    expect(within(dialog).queryByRole("button", { name: /Back to the/ })).toBeNull();
    expect(within(dialog).queryByRole("button", { name: /Remove this/ })).toBeNull();
  });
});

describe("A new role", () => {
  it("starts as a copy of a chosen role and is saved under an id made from its name", async () => {
    const fetchImpl = await renderRoles();
    fetchImpl.routes[`PUT ${ROLE_URL}/strict_reviewer`] = definitionsPayload();
    fireEvent.click(screen.getByRole("button", { name: "New role" }));
    const start = await screen.findByRole("dialog", { name: "New role" });
    fireEvent.change(within(start).getByLabelText("Start from"), { target: { value: "code_reviewer" } });
    fireEvent.click(within(start).getByRole("button", { name: "Continue" }));

    const form = await screen.findByRole("dialog", { name: "New role" });
    await within(form).findByLabelText("Prompt");
    expect(within(form).getByLabelText("Name")).toHaveValue("");
    expect(within(form).getByLabelText("Read")).toBeChecked();
    fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "Strict Reviewer" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    const call = sent(fetchImpl, "PUT")[0];
    expect(call.url).toBe(`${ROLE_URL}/strict_reviewer`);
    expect(call.body.copy_of).toBe("code_reviewer");
    expect(call.body.fields.name).toBe("Strict Reviewer");
  });

  it("starts empty unless a role to copy is chosen", async () => {
    const fetchImpl = await renderRoles();
    fetchImpl.routes[`PUT ${ROLE_URL}/doc_writer`] = definitionsPayload();
    fireEvent.click(screen.getByRole("button", { name: "New role" }));
    const start = await screen.findByRole("dialog", { name: "New role" });
    expect(within(start).getByLabelText("Start from")).toHaveDisplayValue("An empty role");
    fireEvent.click(within(start).getByRole("button", { name: "Continue" }));

    const form = await screen.findByRole("dialog", { name: "New role" });
    expect(await within(form).findByLabelText("Prompt")).toHaveValue("Say here what this role does.\n{completion_marker}");
    expect(within(form).getByLabelText("What it does")).toHaveValue("");
    fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "Doc writer" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].url).toBe(`${ROLE_URL}/doc_writer`);
    expect(sent(fetchImpl, "PUT")[0].body.copy_of).toBe("_blank");
  });
});

describe("A role's model", () => {
  it("is chosen from a list, with the project's default first", async () => {
    const { fetchImpl, dialog } = await openRole();
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    const model = within(dialog).getByLabelText("Model");
    expect(model.tagName).toBe("SELECT");
    expect(model).toHaveValue("claude-sonnet-5-5");
    expect(within(model).getAllByRole("option")[0]).toHaveTextContent(/default/);
    fireEvent.change(model, { target: { value: "" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].body.fields.models).toEqual([]);
  });

  it("takes a model the list does not have", async () => {
    const { fetchImpl, dialog } = await openRole();
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    expect(within(dialog).queryByLabelText("Model id")).toBeNull();
    fireEvent.change(within(dialog).getByLabelText("Model"), { target: { value: "_other" } });
    fireEvent.change(within(dialog).getByLabelText("Model id"), { target: { value: "some-new-model" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].body.fields.models).toEqual(["some-new-model"]);
  });
});

describe("What an approval needs", () => {
  const REVIEWER = { approve_needs: "checked" };
  const reviewerRoutes = (fields = REVIEWER) => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = definitionsPayload({ roles: [editableRole(fields)] });
    return routes;
  };

  it("is a field of a reviewer role, with its three values in words", async () => {
    const { dialog } = await openRole("Code Reviewer", reviewerRoutes());
    const field = within(dialog).getByLabelText("An approval needs");
    expect(field).toHaveValue("checked");
    expect(within(field).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "Each criterion checked: a check it ran, a file it read, or its judgement with a reason",
      "A check that ran for each criterion, or its judgement with a reason",
      "The reviewer's word",
    ]);
  });

  it("is not shown for a role that does not return a verdict", async () => {
    const { dialog } = await openRole("Code Reviewer");
    expect(within(dialog).queryByLabelText("An approval needs")).toBeNull();
    fireEvent.change(within(dialog).getByLabelText("Its run ends when"), { target: { value: "done" } });
    expect(within(dialog).queryByLabelText("An approval needs")).toBeNull();
  });

  it("is saved with the project's role", async () => {
    const { fetchImpl, dialog } = await openRole("Code Reviewer", reviewerRoutes({ approve_needs: "ran" }));
    expect(within(dialog).getByLabelText("An approval needs")).toHaveValue("ran");
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    fireEvent.change(within(dialog).getByLabelText("An approval needs"), { target: { value: "stated" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].url).toBe(`${ROLE_URL}/code_reviewer`);
    expect(sent(fetchImpl, "PUT")[0].body.fields.approve_needs).toBe("stated");
  });
});

describe("A role's write scope", () => {
  const withScope = (write_scope) => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = definitionsPayload({ roles: [editableRole({ write_scope })] });
    return routes;
  };

  it("is saved as it was opened: none, all or its paths", async () => {
    for (const scope of ["none", "all", ["docs/**", "*.md"]]) {
      const { fetchImpl, dialog } = await openRole("Code Reviewer", withScope(scope));
      fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
      if (Array.isArray(scope)) {
        expect(within(dialog).getByLabelText(/^Paths it may change/)).toHaveValue("docs/**\n*.md");
      }
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
      await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
      expect(sent(fetchImpl, "PUT")[0].body.fields.write_scope).toEqual(scope);
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      cleanup();
    }
  });

  it("is changed to paths, one pattern on each line", async () => {
    const { fetchImpl, dialog } = await openRole("Code Reviewer", withScope("all"));
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    fireEvent.change(within(dialog).getByLabelText("Files it may change on the task's branch"), {
      target: { value: "paths" },
    });
    fireEvent.change(within(dialog).getByLabelText(/^Paths it may change/), { target: { value: "docs/**\n\n tests/** " } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].body.fields.write_scope).toEqual(["docs/**", "tests/**"]);
  });

  it("offers only Not said and Nothing to a role that runs in a sandbox or runs no command", async () => {
    for (const run_scope of ["sandbox", "none"]) {
      const routes = settingsRoutes();
      routes[DEFINITIONS_URL] = definitionsPayload({ roles: [editableRole({ write_scope: null, run_scope })] });
      const { dialog } = await openRole("Code Reviewer", routes);
      const select = within(dialog).getByLabelText("Files it may change on the task's branch");
      expect([...select.options].map((option) => option.value)).toEqual(["unset", "none"]);
      cleanup();
    }
    const { dialog } = await openRole("Code Reviewer", withScope("all"));
    const select = within(dialog).getByLabelText("Files it may change on the task's branch");
    expect(select.options.length).toBe(4);
  });

  it("keeps Not said for a role with no branch, so an unrelated save does not turn the check on", async () => {
    for (const run_scope of ["sandbox", "none"]) {
      const routes = settingsRoutes();
      routes[DEFINITIONS_URL] = definitionsPayload({ roles: [editableRole({ write_scope: null, run_scope })] });
      const { fetchImpl, dialog } = await openRole("Code Reviewer", routes);
      fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
      const select = within(dialog).getByLabelText("Files it may change on the task's branch");
      expect(select).toHaveValue("unset");
      fireEvent.click(within(dialog).getByLabelText("Escalate"));
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
      await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
      expect(sent(fetchImpl, "PUT")[0].body.fields.write_scope).toBeNull();
      cleanup();
    }
  });

  it("asks for a path when paths are chosen and none is listed", async () => {
    const { fetchImpl, dialog } = await openRole("Code Reviewer", withScope("all"));
    fireEvent.change(within(dialog).getByLabelText("Files it may change on the task's branch"), {
      target: { value: "paths" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByText(/List at least one path/)).toBeInTheDocument();
    expect(sent(fetchImpl, "PUT")).toHaveLength(0);
  });
});

describe("A role's models and when a step moves up", () => {
  it("has one model that never moves up, and no number to set", async () => {
    const { dialog } = await openRole();
    expect(within(dialog).queryByLabelText("Failures on one model before it moves up")).toBeNull();
  });

  it("lists the models cheapest first and how many failures on one before the next", async () => {
    const { fetchImpl, dialog } = await openRole();
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    fireEvent.click(within(dialog).getByRole("button", { name: "Add a model it moves up to" }));
    fireEvent.change(within(dialog).getByLabelText("Moves up to 1"), { target: { value: "claude-opus-5-5" } });
    fireEvent.change(within(dialog).getByLabelText("Failures on one model before it moves up"), {
      target: { value: "3" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    const { fields } = sent(fetchImpl, "PUT")[0].body;
    expect(fields.models).toEqual(["claude-sonnet-5-5", "claude-opus-5-5"]);
    expect(fields.escalate_after).toBe(3);
  });

  it("opens a role that has several models with each of them", async () => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = definitionsPayload({
      roles: [editableRole({ models: ["claude-sonnet-5-5", "claude-opus-5-5", "a-model-not-listed"], escalate_after: 4 })],
    });
    const { dialog } = await openRole("Code Reviewer", routes);
    expect(within(dialog).getByLabelText("Model")).toHaveValue("claude-sonnet-5-5");
    expect(within(dialog).getByLabelText("Moves up to 1")).toHaveValue("claude-opus-5-5");
    // A model the list does not have is shown as typed.
    expect(within(dialog).getByLabelText("Moves up to 2")).toHaveValue("_other");
    expect(within(dialog).getByLabelText("Moves up to 2 id")).toHaveValue("a-model-not-listed");
    expect(within(dialog).getByLabelText("Failures on one model before it moves up")).toHaveValue("4");
  });

  it("refuses a model it moves up to that is not named, or a number below one", async () => {
    const { fetchImpl, dialog } = await openRole();
    fireEvent.click(within(dialog).getByRole("button", { name: "Add a model it moves up to" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByText(/Name each model it moves up to/)).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Moves up to 1"), { target: { value: "claude-opus-5-5" } });
    fireEvent.change(within(dialog).getByLabelText("Failures on one model before it moves up"), {
      target: { value: "0" },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByText(/whole number, 1 or more/)).toBeInTheDocument();
    expect(sent(fetchImpl, "PUT")).toHaveLength(0);
  });

  it("takes a model away from the ones it moves up to", async () => {
    const { dialog } = await openRole();
    fireEvent.click(within(dialog).getByRole("button", { name: "Add a model it moves up to" }));
    expect(within(dialog).getByLabelText("Moves up to 1")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove moves up to 1" }));
    expect(within(dialog).queryByLabelText("Moves up to 1")).toBeNull();
  });
});

describe("Editing a workflow's steps", () => {
  async function openSteps() {
    const fetchImpl = createFakeFetch(settingsRoutes());
    renderApp(WORKFLOW, fetchImpl);
    await screen.findByRole("table", { name: "Steps of the workflow" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Edit steps" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const dialog = await screen.findByRole("dialog", { name: "Standard Development" });
    return { fetchImpl, dialog };
  }

  // The step whose fields are shown beside the graph.
  const choose = (dialog, title) => fireEvent.click(within(dialog).getByRole("button", { name: new RegExp(`^Step \\d+: ${title}$`) }));
  const picked = (dialog, label) => within(within(dialog).getByLabelText(label)).getByRole("option", { selected: true });

  it("opens as a graph: the steps in order, with a line wherever a task leaves the order", async () => {
    const { dialog } = await openSteps();
    const graph = within(dialog).getByRole("group", { name: "Steps" });
    // The step that marks a task done is the end of the graph, not a step to edit.
    expect(within(graph).getAllByRole("button").map((node) => node.getAttribute("aria-label"))).toEqual([
      "Step 1: Develop",
      "Step 2: Test",
      "Step 3: Review",
      "Step 4: Merge approval",
      "Step 5: Merge",
    ]);
    expect(graph).toHaveTextContent("Done");
    // In words under each step: what does not simply go on to the next one.
    expect(graph).toHaveTextContent("failed ↑ 1");
    expect(graph).toHaveTextContent("denied, steered ↑ 1");
    expect(graph).toHaveTextContent("failed, conflict ↑ 1");
    // Every way back leads to Develop: one line beside the rail.
    expect(graph.querySelectorAll(".wf-graph__line")).toHaveLength(1);

    // The first step is shown beside it; another is one click away.
    expect(within(dialog).getByLabelText("Name of step 1")).toHaveValue("Develop");
    choose(dialog, "Test");
    expect(within(dialog).getByLabelText("Name of step 2")).toHaveValue("Test");
    expect(within(dialog).getByLabelText("Who does Test")).toHaveValue("_builtin:run_tests");
    expect(picked(dialog, "Test: when the tests pass")).toHaveTextContent("on to 3, Review");
    expect(picked(dialog, "Test: when the tests fail")).toHaveTextContent("back to 1, Develop");
    choose(dialog, "Merge");
    expect(picked(dialog, "Merge: when it merges")).toHaveTextContent("the task is done");
    expect(within(dialog).queryByRole("checkbox")).toBeNull();
  });

  it("saves the shipped workflow exactly as it was when nothing is changed", async () => {
    const { fetchImpl, dialog } = await openSteps();
    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = definitionsPayload();
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    const { fields } = sent(fetchImpl, "PUT")[0].body;
    const before = definitionsPayload().workflows.find((workflow) => workflow.id === "development");
    expect(fields.steps).toEqual(
      before.steps.map((step) => ({ id: step.id, role: step.role, policy: step.policy ?? null, then: step.then })),
    );
  });

  it("saves the steps: one removed, another sent elsewhere, a renamed step still pointed at", async () => {
    const { fetchImpl, dialog } = await openSteps();
    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = definitionsPayload();
    choose(dialog, "Review");
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove Review" }));
    // With Review gone, the tests passing leads on to what is now below: the approval.
    choose(dialog, "Test");
    expect(picked(dialog, "Test: when the tests pass")).toHaveTextContent("on to 3, Merge approval");
    choose(dialog, "Develop");
    fireEvent.change(within(dialog).getByLabelText("Name of step 1"), { target: { value: "Build" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    const { fields } = sent(fetchImpl, "PUT")[0].body;
    expect(fields.name).toBe("Standard Development");
    expect(fields.steps.map((step) => step.id)).toEqual(["build", "test", "merge_approval", "merge", "done"]);
    expect(fields.steps[1]).toEqual({
      id: "test",
      role: "_builtin:run_tests",
      policy: null,
      then: {
        success: { to: "merge_approval", carry_output: false },
        failure: { to: "build", carry_output: true },
      },
    });
    expect(fields.steps[2].policy).toBe("merge_approval");
    expect(fields.steps[4]).toEqual({ id: "done", role: "_builtin:mark_done", policy: null, then: {} });
  });

  it("keeps the sequence when a step is moved or added", async () => {
    const { fetchImpl, dialog } = await openSteps();
    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = definitionsPayload();
    expect(within(dialog).getByRole("button", { name: "Move Develop up" })).toBeDisabled();

    fireEvent.click(within(dialog).getByRole("button", { name: "Add a step" }));
    // The new step is the last one and is the one shown; the merge now leads on to it.
    fireEvent.change(within(dialog).getByLabelText("Name of step 6"), { target: { value: "Announce" } });
    expect(within(dialog).getByLabelText("Who does Announce")).toHaveValue("developer");
    expect(picked(dialog, "Announce: when it says it is done")).toHaveTextContent("the task is done");

    // Choosing who does a step fills in where each of its endings leads: on,
    // and otherwise back to the last step that did the work.
    fireEvent.change(within(dialog).getByLabelText("Who does Announce"), { target: { value: "code_reviewer" } });
    expect(picked(dialog, "Announce: when it approves")).toHaveTextContent("the task is done");
    expect(picked(dialog, "Announce: when it denies")).toHaveTextContent("back to 1, Develop");

    fireEvent.click(within(dialog).getByRole("button", { name: "Move Announce up" }));
    expect(within(dialog).getByLabelText("Name of step 5")).toHaveValue("Announce");
    expect(picked(dialog, "Announce: when it approves")).toHaveTextContent("on to 6, Merge");
    choose(dialog, "Merge approval");
    expect(picked(dialog, "Merge approval: when the user approves")).toHaveTextContent("on to 5, Announce");
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    const { steps } = sent(fetchImpl, "PUT")[0].body.fields;
    expect(steps.map((step) => step.id)).toEqual(["develop", "test", "review", "merge_approval", "announce", "merge", "done"]);
    expect(steps[4].then).toEqual({
      approve: { to: "merge", carry_output: false },
      deny: { to: "develop", carry_output: true },
      steer: { to: "develop", carry_output: true },
    });
    expect(steps[5].then.success).toEqual({ to: "done", carry_output: false });
  });

  it("refuses two steps with the same name before asking the API", async () => {
    const { fetchImpl, dialog } = await openSteps();
    fireEvent.click(within(dialog).getByRole("button", { name: "Step 2: Test" }));
    fireEvent.change(within(dialog).getByLabelText("Name of step 2"), { target: { value: "Develop" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Two steps are called Develop.");
    expect(sent(fetchImpl, "PUT")).toHaveLength(0);
  });

  it("starts a new workflow as a copy of this one", async () => {
    const fetchImpl = createFakeFetch(settingsRoutes());
    renderApp(WORKFLOW, fetchImpl);
    await screen.findByRole("table", { name: "Steps of the workflow" });
    await waitFor(() => expect(screen.getByRole("button", { name: "New workflow" })).toBeEnabled());
    fetchImpl.routes[`PUT ${WORKFLOW_URL}/careful_development`] = definitionsPayload();
    fireEvent.click(screen.getByRole("button", { name: "New workflow" }));
    const start = await screen.findByRole("dialog", { name: "New workflow" });
    expect(within(start).getByLabelText("Start from")).toHaveDisplayValue("An empty workflow");
    fireEvent.change(within(start).getByLabelText("Start from"), { target: { value: "development" } });
    fireEvent.click(within(start).getByRole("button", { name: "Continue" }));
    const dialog = await screen.findByRole("dialog", { name: "New workflow" });
    await within(dialog).findByLabelText("Name");
    fireEvent.change(within(dialog).getByLabelText("Name"), { target: { value: "Careful development" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].url).toBe(`${WORKFLOW_URL}/careful_development`);
    expect(sent(fetchImpl, "PUT")[0].body.copy_of).toBe("development");
  });

  it("shows definitions load failures and lets users edit inactive project workflows", async () => {
    const failedRoutes = settingsRoutes();
    failedRoutes[DEFINITIONS_URL] = reply(500, { error: "Could not read definitions." });
    renderApp(WORKFLOW, createFakeFetch(failedRoutes));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not read definitions.");

    const routes = settingsRoutes();
    const payload = definitionsPayload();
    payload.workflows = payload.workflows.map((wf) => (wf.id === "light" ? { ...wf, origin: "own" } : wf));
    routes[DEFINITIONS_URL] = payload;
    renderApp(WORKFLOW, createFakeFetch(routes));
    const others = await screen.findByRole("region", { name: "Other workflows" });
    expect(others).toHaveTextContent("Light Review");
    expect(others).toHaveTextContent("this project's own");
    fireEvent.click(within(others).getByRole("button", { name: "Edit workflow Light Review" }));
    expect(await screen.findByRole("dialog", { name: "Light Review" })).toBeInTheDocument();
  });

  it("keeps 'the task is done' selectable on non-last steps and clears stale gate policy", async () => {
    const { fetchImpl, dialog } = await openSteps();
    choose(dialog, "Develop");
    const dest = within(dialog).getByLabelText("Develop: when it says it is done");
    expect(within(dest).getByRole("option", { name: "the task is done" })).toBeInTheDocument();
    fireEvent.change(dest, { target: { value: "_end" } });
    expect(picked(dialog, "Develop: when it says it is done")).toHaveTextContent("the task is done");

    choose(dialog, "Merge approval");
    expect(within(dialog).getByLabelText("It stops for a user when")).toHaveValue("merge_approval");
    fireEvent.change(within(dialog).getByLabelText("Who does Merge approval"), { target: { value: "code_reviewer" } });
    fireEvent.change(within(dialog).getByLabelText("Who does Merge approval"), { target: { value: "_builtin:human_gate" } });
    expect(within(dialog).getByLabelText("It stops for a user when")).toHaveValue("");

    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = definitionsPayload();
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
  });

  it("adds a command step, saves its command and time limit, and reads them back the same", async () => {
    const { fetchImpl, dialog } = await openSteps();
    expect(within(dialog).queryByLabelText("Command, on one line")).toBeNull();
    expect(within(dialog).queryByLabelText("Time limit in seconds, 0 for none")).toBeNull();

    fireEvent.click(within(dialog).getByRole("button", { name: "Add a step" }));
    fireEvent.change(within(dialog).getByLabelText("Name of step 6"), { target: { value: "Lint" } });
    fireEvent.change(within(dialog).getByLabelText("Who does Lint"), { target: { value: "_builtin:command" } });

    const commandField = within(dialog).getByLabelText("Command, on one line");
    const timeoutField = within(dialog).getByLabelText("Time limit in seconds, 0 for none");
    expect(commandField).toHaveValue("");
    expect(timeoutField).toHaveValue("");

    fireEvent.change(commandField, { target: { value: "  ./venv/bin/ruff check foreman tests  " } });
    fireEvent.change(timeoutField, { target: { value: "300" } });

    const savedPayload = definitionsPayload();
    const updatedWorkflow = savedPayload.workflows.find((wf) => wf.id === "development");
    updatedWorkflow.steps.splice(updatedWorkflow.steps.length - 1, 0, {
      id: "lint",
      role: "_builtin:command",
      policy: null,
      command: "./venv/bin/ruff check foreman tests",
      timeout_seconds: 300,
      then: { success: { to: "done", carry_output: false }, failure: { to: "develop", carry_output: true } },
      routes: [
        { outcome: "success", to: "done", when: [], carry_output: false },
        { outcome: "failure", to: "develop", when: [], carry_output: true },
      ],
    });
    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = savedPayload;
    fetchImpl.routes[DEFINITIONS_URL] = savedPayload;

    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    const savedLint = sent(fetchImpl, "PUT")[0].body.fields.steps.find((step) => step.id === "lint");
    expect(savedLint).toEqual({
      id: "lint",
      role: "_builtin:command",
      policy: null,
      command: "./venv/bin/ruff check foreman tests",
      timeout_seconds: 300,
      then: {
        success: { to: "done", carry_output: false },
        failure: { to: "develop", carry_output: true },
      },
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    // Reopening the editor reads the saved command and time limit back the same.
    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const reopened = await screen.findByRole("dialog", { name: "Standard Development" });
    choose(reopened, "Lint");
    expect(within(reopened).getByLabelText("Command, on one line")).toHaveValue("./venv/bin/ruff check foreman tests");
    expect(within(reopened).getByLabelText("Time limit in seconds, 0 for none")).toHaveValue("300");

    // 0 means no limit; clearing the field sends null so the step returns to the default.
    fireEvent.change(within(reopened).getByLabelText("Time limit in seconds, 0 for none"), { target: { value: "0" } });
    fireEvent.click(within(reopened).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(2));
    expect(sent(fetchImpl, "PUT")[1].body.fields.steps.find((step) => step.id === "lint").timeout_seconds).toBe(0);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const cleared = await screen.findByRole("dialog", { name: "Standard Development" });
    choose(cleared, "Lint");
    fireEvent.change(within(cleared).getByLabelText("Time limit in seconds, 0 for none"), { target: { value: "" } });
    fireEvent.click(within(cleared).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(3));
    expect(sent(fetchImpl, "PUT")[2].body.fields.steps.find((step) => step.id === "lint").timeout_seconds).toBeNull();
  });

  it("shows the missing-command message at the Command field and selects that step when another was open", async () => {
    const { fetchImpl, dialog } = await openSteps();
    fireEvent.click(within(dialog).getByRole("button", { name: "Add a step" }));
    fireEvent.change(within(dialog).getByLabelText("Name of step 6"), { target: { value: "Lint" } });
    fireEvent.change(within(dialog).getByLabelText("Who does Lint"), { target: { value: "_builtin:command" } });

    // Move focus to another step before clicking Save.
    choose(dialog, "Develop");
    expect(within(dialog).queryByLabelText("Command, on one line")).toBeNull();

    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    const commandField = await within(dialog).findByLabelText("Command, on one line");
    const message = within(dialog).getByText("Enter the command this step runs.");
    expect(commandField).toHaveAttribute("aria-invalid", "true");
    expect(commandField.getAttribute("aria-describedby")).toContain(message.id);
    expect(within(dialog).queryByRole("alert")).toBeNull();
    expect(sent(fetchImpl, "PUT")).toHaveLength(0);

    // Typing a command clears the inline error.
    fireEvent.change(commandField, { target: { value: "make lint" } });
    expect(commandField).not.toHaveAttribute("aria-invalid");
    expect(within(dialog).queryByText("Enter the command this step runs.")).toBeNull();
  });

  it("validates timeout_seconds inline, surfaces API field refusals at the field, and clears fields when role changes", async () => {
    const { fetchImpl, dialog } = await openSteps();
    fireEvent.click(within(dialog).getByRole("button", { name: "Add a step" }));
    fireEvent.change(within(dialog).getByLabelText("Name of step 6"), { target: { value: "Lint" } });
    fireEvent.change(within(dialog).getByLabelText("Who does Lint"), { target: { value: "_builtin:command" } });
    fireEvent.change(within(dialog).getByLabelText("Command, on one line"), { target: { value: "make lint" } });
    fireEvent.change(within(dialog).getByLabelText("Time limit in seconds, 0 for none"), { target: { value: "-5" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    const timeoutField = within(dialog).getByLabelText("Time limit in seconds, 0 for none");
    const timeoutErr = await within(dialog).findByText("Enter a whole number of seconds, or 0 for no limit.");
    expect(timeoutField).toHaveAttribute("aria-invalid", "true");
    expect(timeoutField.getAttribute("aria-describedby")).toContain(timeoutErr.id);
    expect(sent(fetchImpl, "PUT")).toHaveLength(0);

    // Valid timeout, but API refuses the command with a step field reference.
    fireEvent.change(timeoutField, { target: { value: "60" } });
    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = reply(400, {
      error: "the workflow: step 'lint': command is one line; put a longer one in a script.",
      code: "invalid_request",
      field: "steps.lint.command",
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    const apiErr = await within(dialog).findByText(
      "the workflow: step 'lint': command is one line; put a longer one in a script.",
    );
    expect(within(dialog).getByLabelText("Command, on one line")).toHaveAttribute("aria-invalid", "true");
    expect(within(dialog).getByLabelText("Command, on one line").getAttribute("aria-describedby")).toContain(apiErr.id);
    expect(within(dialog).queryByRole("alert")).toBeNull();

    // Switching Done by away from A command hides the fields and omits command/timeout_seconds.
    fireEvent.change(within(dialog).getByLabelText("Who does Lint"), { target: { value: "developer" } });
    expect(within(dialog).queryByLabelText("Command, on one line")).toBeNull();
    expect(within(dialog).queryByLabelText("Time limit in seconds, 0 for none")).toBeNull();
    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = definitionsPayload();
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(2));
    const switched = sent(fetchImpl, "PUT")[1].body.fields.steps.find((step) => step.id === "lint");
    expect("command" in switched).toBe(false);
    expect("timeout_seconds" in switched).toBe(false);
  });

  it("sends command and timeout_seconds in routes mode when a workflow uses fact conditions", async () => {
    const { fetchImpl, dialog } = await openSteps();
    fireEvent.click(within(dialog).getByRole("button", { name: "Add a step" }));
    fireEvent.change(within(dialog).getByLabelText("Name of step 6"), { target: { value: "Lint" } });
    fireEvent.change(within(dialog).getByLabelText("Who does Lint"), { target: { value: "_builtin:command" } });
    fireEvent.change(within(dialog).getByLabelText("Command, on one line"), { target: { value: "ruff check ." } });
    fireEvent.change(within(dialog).getByLabelText("Time limit in seconds, 0 for none"), { target: { value: "120" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Add condition" }));

    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = definitionsPayload();
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    const savedLint = sent(fetchImpl, "PUT")[0].body.fields.steps.find((step) => step.id === "lint");
    expect(savedLint.command).toBe("ruff check .");
    expect(savedLint.timeout_seconds).toBe(120);
    expect(Array.isArray(savedLint.routes)).toBe(true);
  });
});

describe("Definition editor safety and Codex backend support", () => {
  it("shows which roles use Codex and allows switching an unrestricted role to no tools", async () => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = definitionsPayload({ roles: [
      editableRole({ backend: "codex", models: ["gpt-test"], tools: { every: true, chosen: [] } }),
    ] });
    const { dialog } = await openRole("Code Reviewer", routes);
    expect(screen.getByRole("cell", { name: "Codex" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByLabelText("Every tool the agent program has"));
    expect(within(dialog).getByText("No tools selected.")).toBeInTheDocument();
  });

  it("keeps reviewer restrictions and asks for sandbox consent when switching to Codex", async () => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = definitionsPayload({ roles: [editableRole({ run_scope: "sandbox" })] });
    const { fetchImpl, dialog } = await openRole("Code Reviewer", routes);
    fetchImpl.routes[`PUT ${ROLE_URL}/code_reviewer`] = definitionsPayload();
    const form = within(dialog);
    fireEvent.change(form.getByLabelText("Runs on"), { target: { value: "codex" } });
    expect(form.getByLabelText("Every tool the agent program has")).not.toBeChecked();
    expect(form.getByText(/^Its tools stay: Read, Grep, Glob\.$/)).toBeInTheDocument();
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    expect(await form.findByText(/Review and accept open reads/)).toBeInTheDocument();
    fireEvent.click(form.getByLabelText(/I accept open reads/));
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    expect(await form.findByText(/Choose a Codex model/)).toBeInTheDocument();
    fireEvent.change(form.getByLabelText("Model"), { target: { value: "_other" } });
    fireEvent.change(form.getByLabelText("Model id"), { target: { value: "gpt-example" } });
    fireEvent.click(form.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].body.fields).toMatchObject({
      backend: "codex", models: ["gpt-example"], accept_open_reads: true,
      tools: { every: false, chosen: ["Read", "Grep", "Glob"] },
    });
  });

  it("warns before discarding unsaved edits on Cancel or Edit as text, and blocks duplicate new names", async () => {
    const { fetchImpl, dialog } = await openRole();
    fireEvent.change(within(dialog).getByLabelText("What it does"), { target: { value: "Changed description" } });

    fireEvent.click(within(dialog).getByRole("button", { name: "Edit as text" }));
    const modeConfirm = await screen.findByRole("dialog", { name: "Switch to TOML text?" });
    fireEvent.click(within(modeConfirm).getByRole("button", { name: "Keep editing" }));
    expect(within(dialog).getByLabelText("What it does")).toHaveValue("Changed description");

    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    const closeConfirm = await screen.findByRole("dialog", { name: "Discard unsaved changes?" });
    fireEvent.click(within(closeConfirm).getByRole("button", { name: "Discard changes" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "New role" }));
    const start = await screen.findByRole("dialog", { name: "New role" });
    fireEvent.click(within(start).getByRole("button", { name: "Continue" }));
    const newDialog = await screen.findByRole("dialog", { name: "New role" });
    await within(newDialog).findByLabelText("Name");
    fireEvent.change(within(newDialog).getByLabelText("Name"), { target: { value: "Code Reviewer" } });
    fireEvent.click(within(newDialog).getByRole("button", { name: "Save" }));
    expect(await within(newDialog).findByRole("alert")).toHaveTextContent('A role named "Code Reviewer" already exists.');
    expect(sent(fetchImpl, "PUT")).toHaveLength(0);
  });
});

describe("Definitions that cannot be used", () => {
  const reason = "role 'developer' of project 'foreman': [prompt] template: {task_title!r} cannot be filled";
  const broken = [{ kind: "role", id: "developer", name: "developer", origin: "changed", reason, text: "[role]\nid = 'developer'\n" }];

  it("shows why a stored role cannot be used and saves its corrected text", async () => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = { ...definitionsPayload(), broken };
    routes[`PUT ${ROLE_URL}/developer`] = definitionsPayload();
    const fetchImpl = await renderRoles(routes);
    const table = screen.getByRole("table", { name: "Roles that cannot be used" });
    expect(within(table).getByText(reason)).toBeInTheDocument();
    fireEvent.click(within(table).getByRole("button", { name: "Correct role developer" }));
    const dialog = await screen.findByRole("dialog", { name: "developer" });
    expect(within(dialog).queryByRole("button", { name: "Edit as a form" })).toBeNull();
    const text = within(dialog).getByLabelText("The role as TOML");
    expect(text).toHaveValue(broken[0].text);
    fireEvent.change(text, { target: { value: "[role]\nid = 'corrected'\n" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
    expect(sent(fetchImpl, "PUT")[0].body).toEqual({ text: "[role]\nid = 'corrected'\n" });
  });

  it("opens a stored workflow for correction when the project's workflow cannot be read", async () => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = {
      ...definitionsPayload(),
      broken: [{ kind: "workflow", id: "development", name: "development", origin: "changed", reason: "it is broken", text: "x" }],
    };
    routes["GET /api/v1/projects/foreman/workflow"] = reply(400, { error: "The workflow could not be loaded.", code: "invalid_request" });
    renderApp(WORKFLOW, createFakeFetch(routes));
    fireEvent.click(await screen.findByRole("button", { name: "Correct workflow development" }));
    expect(await screen.findByRole("dialog", { name: "development" })).toBeInTheDocument();
  });
});

describe("A workflow with a warning", () => {
  const WARNING = "Step 'test' (_builtin:run_tests) has no route for a conflict.";

  function warned() {
    const payload = definitionsPayload();
    payload.workflows[0].warnings = [WARNING];
    return payload;
  }

  it("is saved, and the page says the warning after the editor has closed", async () => {
    const fetchImpl = createFakeFetch(settingsRoutes());
    renderApp(WORKFLOW, fetchImpl);
    await screen.findByRole("table", { name: "Steps of the workflow" });
    expect(screen.queryByText(/has no route for a conflict/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const dialog = await screen.findByRole("dialog", { name: "Standard Development" });
    fetchImpl.routes[`PUT ${WORKFLOW_URL}/development`] = warned();
    fetchImpl.routes[DEFINITIONS_URL] = warned();
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await screen.findByText(/has no route for a conflict/)).toHaveTextContent(
      `Warning for Standard Development development: ${WARNING}`,
    );
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(sent(fetchImpl, "PUT")).toHaveLength(1);
  });

  it("says it in the editor, as a form and as text", async () => {
    const routes = settingsRoutes();
    routes[DEFINITIONS_URL] = warned();
    renderApp(WORKFLOW, createFakeFetch(routes));
    await screen.findByText(/has no route for a conflict/);
    fireEvent.click(screen.getByRole("button", { name: "Edit steps" }));
    const dialog = await screen.findByRole("dialog", { name: "Standard Development" });
    expect(within(dialog).getByText(/has no route for a conflict/)).toHaveTextContent("as last saved");
    fireEvent.click(within(dialog).getByRole("button", { name: "Edit as text" }));
    expect(within(dialog).getByText(/has no route for a conflict/)).toBeInTheDocument();
  });
});
