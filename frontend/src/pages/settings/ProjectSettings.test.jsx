import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import {
  COPIES,
  COPIES_URL,
  copy,
  DEVELOPMENT,
  LIGHT,
  PLANNED,
  PRUNE_URL,
  SAVE_URL,
  settingsPayload,
  settingsRoutes,
  SETTINGS_URL,
  WORKFLOW_URL,
} from "../../testing/settingsFixture";

const GENERAL = "/dashboard/projects/foreman/settings";
const WORKFLOW = "/dashboard/projects/foreman/settings/workflow";
const ROLES = "/dashboard/projects/foreman/settings/roles";
const PEOPLE = "/dashboard/projects/foreman/settings/people";

async function renderGeneral(routes = settingsRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  renderApp(GENERAL, fetchImpl);
  await screen.findByLabelText("Spend per sprint");
  return fetchImpl;
}

const saves = (fetchImpl) => fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === SAVE_URL);

describe("the page around project settings", () => {
  it("is a page of its own: five tabs, no work controls and no Needs you", async () => {
    await renderGeneral();
    expect(screen.getByRole("heading", { level: 1, name: "Settings" })).toBeInTheDocument();
    expect(await within(screen.getByRole("region", { name: "This machine" })).findByText("/srv/foreman")).toBeInTheDocument();
    const tabs = screen.getByRole("navigation", { name: "Project settings" });
    expect(within(tabs).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([GENERAL, WORKFLOW, ROLES, PEOPLE, `${GENERAL}/notes`]);
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveTextContent("General");
    expect(screen.queryByRole("region", { name: /needs you/i })).toBeNull();
    expect(screen.queryByText(/Needs you/i, { selector: "h2" })).toBeNull();
    // The project's work is on its Sprints, and the manager in the top bar.
    const banner = screen.getByRole("banner");
    expect(within(banner).queryByRole("button", { name: "Pause" })).toBeNull();
    expect(within(banner).getByRole("button", { name: "Manager" })).toBeInTheDocument();
  });

  it("says when the project does not exist", async () => {
    renderApp("/dashboard/projects/nope/settings", createFakeFetch(settingsRoutes()));
    expect(await screen.findByRole("heading", { name: "There is no project nope" })).toBeInTheDocument();
  });
});

describe("General: every field reads its real value", () => {
  it("shows what the API says each setting is", async () => {
    await renderGeneral();
    expect(screen.getByLabelText("Plans")).toHaveValue("human");
    expect(screen.getByLabelText("Merges")).toHaveValue("auto");
    expect(screen.getByLabelText("Merges").selectedOptions[0]).toHaveTextContent("Foreman");
    expect(screen.getByLabelText("Unplanned backlog work")).toHaveValue("directed");
    // What only matters once Foreman starts backlog work is not asked before.
    expect(screen.queryByLabelText("Unplanned tasks per sprint")).toBeNull();
    expect(screen.queryByLabelText("Requests from agents and other systems")).toBeNull();
    fireEvent.change(screen.getByLabelText("Unplanned backlog work"), { target: { value: "autonomous" } });
    expect(screen.getByLabelText("Unplanned tasks per sprint")).toHaveValue("5");
    expect(screen.getByLabelText("Requests from agents and other systems")).toHaveValue("human");
    expect(screen.getByLabelText("Requests from agents and other systems").selectedOptions[0]).toHaveTextContent(
      "A user accepts them",
    );
    expect(screen.getByLabelText("Spend per task")).toHaveValue("");
    expect(screen.getByLabelText("Spend per sprint")).toHaveValue("12.5");
    expect(screen.getByLabelText("Time per task")).toHaveValue("");
    expect(screen.getByLabelText("Attempts at one step")).toHaveValue("5");
    expect(screen.getByLabelText("Unfinished working copies")).toHaveValue("4");
    expect(screen.getByLabelText("Agents")).toHaveValue("");
    expect(screen.getByLabelText("Manager")).toHaveValue("claude-opus-5-5");
    expect(screen.getByLabelText("Time limit")).toHaveValue("30");
    expect(screen.getByLabelText("Tell me")).toHaveValue("attention");
    expect(screen.getByLabelText("Delete events after")).toHaveValue("");
    expect(screen.getByLabelText("Delete runs after")).toHaveValue("30");
    expect(screen.getByLabelText("Delete prompts after")).toHaveValue("");
  });

  it("says beside a field what a wrong value would do", async () => {
    await renderGeneral();
    const says = (label, words) => expect(screen.getByLabelText(label)).toHaveAccessibleDescription(words);
    says("Number the ADRs in", /Renames its new-<slug>\.md files and rewrites the index/);
    says("Write CHANGELOG.md", /Removes the files in changes\//);
    says("Write status and sprint copies", /Overwrites docs\/STATUS\.md/);
    says("Command", /FOREMAN_TEST_REPORT_DIR/);
    says("Command for chosen tests", /\{tests\}/);
  });

  it("says what CI says of the branch, and why where it is not read, and switches it off", async () => {
    const routes = settingsRoutes({ effective: { ci_token_env: "SHOP_FORGE_TOKEN" } });
    const words = "CI of main is not read: its remote is at gitlab.com, and Foreman reads CI at github.com only.";
    routes[SETTINGS_URL].ci = { state: "not_read", reads: false, words };
    routes[SETTINGS_URL].host_level_settings = ["ci_token_env"];
    const fetchImpl = await renderGeneral(routes);
    const field = screen.getByLabelText("CI of that branch");
    expect(field).toHaveAccessibleDescription(words);
    expect(field).toHaveValue("on");
    expect(screen.getByText("SHOP_FORGE_TOKEN")).toBeInTheDocument();
    fireEvent.change(field, { target: { value: "off" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl).map((call) => call.body)).toEqual([{ settings: { read_ci: false } }]));
  });

  it("shows a limit in minutes that the API holds in milliseconds", async () => {
    await renderGeneral(settingsRoutes({ effective: { time_limit_per_task_ms: 5400000 } }));
    expect(screen.getByLabelText("Time per task")).toHaveValue("90");
  });

  it("lists the exception rules", async () => {
    await renderGeneral(settingsRoutes({ effective: { policy_rules: { docs: { merge_approval: "auto" } } } }));
    const rules = screen.getByRole("list", { name: "Exception rules" });
    expect(within(rules).getByText("docs")).toBeInTheDocument();
    expect(within(rules).getByText("Merges: Foreman")).toBeInTheDocument();
  });

  it("says there are no rules, labels or path groups when there are none", async () => {
    await renderGeneral();
    expect(screen.getAllByText("None")).toHaveLength(3);
  });
});

describe("General: what each field says of itself", () => {
  it("says in an empty field what empty means", async () => {
    await renderGeneral();
    const spend = screen.getByLabelText("Spend per task");
    fireEvent.change(spend, { target: { value: "" } });
    expect(spend).toHaveAttribute("placeholder", "No limit");
  });

  it("reads a field's unit and its hint to a screen reader", async () => {
    await renderGeneral();
    expect(screen.getByLabelText("Time limit")).toHaveAccessibleDescription(/minutes/);
  });
});

describe("General: host-level values are read-only", () => {
  it("shows them as text with the terminal sentence and offers no control", async () => {
    await renderGeneral();
    const machine = screen.getByRole("region", { name: "This machine" });
    expect(within(machine).getByText(/foreman config .* --set key=value/)).toBeInTheDocument();
    expect(within(machine).getByText("foreman config foreman --set key=value")).toBeInTheDocument();
    expect(within(machine).getByText("ln -s ../node_modules frontend/node_modules")).toBeInTheDocument();
    expect(within(machine).getByText("venv")).toBeInTheDocument();
    expect(within(machine).getByText("The default, inside the project's .foreman folder")).toBeInTheDocument();
    expect(within(machine).queryAllByRole("textbox")).toHaveLength(0);
    expect(within(machine).queryAllByRole("combobox")).toHaveLength(0);
    expect(within(machine).queryAllByRole("button")).toHaveLength(0);
  });

  it("edits the test command beside its timeout", async () => {
    const fetchImpl = await renderGeneral(settingsRoutes());
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    const tests = screen.getByRole("region", { name: "Tests" });
    expect(within(tests).getByLabelText("Command")).toHaveValue("./venv/bin/python -m unittest");
    expect(within(tests).getByLabelText("Time limit")).toBeInTheDocument();
    fireEvent.change(within(tests).getByLabelText("Command"), { target: { value: "make check" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body.settings).toEqual({ test_command: "make check" });
  });

  it("edits the command for chosen tests, and says what it means when there is none", async () => {
    const fetchImpl = await renderGeneral(settingsRoutes());
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    const field = within(screen.getByRole("region", { name: "Tests" })).getByLabelText("Command for chosen tests");
    expect(field).toHaveValue("");
    expect(field).toHaveAttribute("placeholder", "None: a plan's checks are not run first");
    fireEvent.change(field, { target: { value: "pytest {tests}" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body.settings).toEqual({ chosen_tests_command: "pytest {tests}" });
  });

  it("never sends a host-level setting", async () => {
    const fetchImpl = await renderGeneral(settingsRoutes());
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    const sent = Object.keys(saves(fetchImpl)[0].body.settings);
    for (const key of ["worktree_root", "worktree_setup_command", "context_dir"]) {
      expect(sent).not.toContain(key);
    }
  });
});

describe("General: Save and Discard", () => {
  it("is not offered until something changes", async () => {
    await renderGeneral();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Discard" })).toBeDisabled();
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "2" } });
    expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Discard" })).toBeEnabled();
  });

  it("turns the checkpoint note on as true, not as the word", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    const repository = screen.getByRole("region", { name: "Repository" });
    const note = within(repository).getByLabelText("Commit a note to docs/checkpoints");
    expect(note.selectedOptions[0]).toHaveTextContent("Never");
    fireEvent.change(note, { target: { value: "on" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body.settings).toEqual({ write_checkpoint_notes: true });
  });

  it("lets a user or Foreman finish sprints, beside who approves merges", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    const who = screen.getByRole("region", { name: "Approvals" });
    expect(within(who).getByLabelText("Finishing a sprint").selectedOptions[0]).toHaveTextContent("A user");
    fireEvent.change(within(who).getByLabelText("Finishing a sprint"), { target: { value: "auto" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body.settings).toEqual({ sprint_completion: "auto" });
  });

  it("sets how many tasks run at once, beside what this machine allows", async () => {
    const fetchImpl = await renderGeneral(settingsRoutes({ effective: { parallel_tasks: 2, max_parallel_tasks: 6 } }));
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    const field = within(screen.getByRole("region", { name: "Parallel work" })).getByLabelText("Tasks at once");
    expect(field).toHaveValue("2");
    expect(field).toHaveAccessibleDescription(/at most 6/);
    fireEvent.change(field, { target: { value: "3" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body).toEqual({ settings: { parallel_tasks: 3 } });
  });

  it("sends only what changed, in the units the API stores", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    fireEvent.change(screen.getByLabelText("Merges"), { target: { value: "human" } });
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "4.5" } });
    fireEvent.change(screen.getByLabelText("Time per task"), { target: { value: "90" } });
    fireEvent.change(screen.getByLabelText("Time limit"), { target: { value: "20" } });
    fireEvent.change(screen.getByLabelText("Spend per sprint"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Delete runs after"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Delete prompts after"), { target: { value: "14" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body).toEqual({
      settings: {
        merge_approval: "human",
        cost_limit_per_task_usd: 4.5,
        time_limit_per_task_ms: 5400000,
        test_timeout_seconds: 1200,
        cost_limit_per_sprint_usd: 0,
        run_retention_days: null,
        prompt_retention_days: 14,
      },
    });
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
  });

  it("reads the page again after saving", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    fetchImpl.routes[SETTINGS_URL] = settingsPayload({ cost_limit_per_task_usd: 4 });
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "4" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await screen.findByText("Saved.");
    await waitFor(() => expect(screen.getByLabelText("Spend per task")).toHaveValue("4"));
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("restores everything on Discard and sends nothing", async () => {
    const fetchImpl = await renderGeneral();
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "9" } });
    fireEvent.change(screen.getByLabelText("Tell me"), { target: { value: "none" } });
    fireEvent.click(screen.getByRole("button", { name: "Add rule" }));
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(screen.getByRole("list", { name: "Exception rules" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(screen.getByLabelText("Spend per task")).toHaveValue("");
    expect(screen.getByLabelText("Tell me")).toHaveValue("attention");
    expect(screen.queryByRole("list", { name: "Exception rules" })).toBeNull();
    expect(saves(fetchImpl)).toHaveLength(0);
  });

  it("adds and removes exception rules, saved with the page", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    fireEvent.click(screen.getByRole("button", { name: "Add rule" }));
    fireEvent.change(screen.getByLabelText("Kind of task"), { target: { value: "docs" } });
    fireEvent.change(screen.getByLabelText("Decision"), { target: { value: "merge_approval" } });
    fireEvent.change(screen.getByLabelText("Decided by"), { target: { value: "auto" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body).toEqual({ settings: { policy_rules: { docs: { merge_approval: "auto" } } } });
  });

  it("removes a rule, and the kind of task with it when it was the last", async () => {
    const fetchImpl = await renderGeneral(
      settingsRoutes({ effective: { policy_rules: { docs: { merge_approval: "auto" }, spike: { triage: "auto" } } } }),
    );
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    fireEvent.click(screen.getByRole("button", { name: "Remove the docs rule for merges" }));
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body).toEqual({ settings: { policy_rules: { spike: { triage: "auto" } } } });
  });

  it("adds and removes project labels and path groups, saved with the page", async () => {
    const fetchImpl = await renderGeneral(
      settingsRoutes({
        effective: {
          labels: { unclear: "needs planning before it is built" },
          path_groups: { docs: ["docs/**"] },
        },
      }),
    );
    fetchImpl.routes[SAVE_URL] = settingsPayload();

    // Existing label and path group render in their lists.
    expect(within(screen.getByRole("list", { name: "Project labels" })).getByText("unclear")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Path groups" })).getByText("docs/**")).toBeInTheDocument();

    // Add a label and a path group, remove the old path group, and save.
    fireEvent.click(screen.getByRole("button", { name: "Add label" }));
    fireEvent.change(screen.getByLabelText("Label name"), { target: { value: "security" } });
    fireEvent.change(screen.getByLabelText("Label meaning"), { target: { value: "requires security review" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));

    fireEvent.click(screen.getByRole("button", { name: "Remove path group docs" }));
    fireEvent.click(screen.getByRole("button", { name: "Add path group" }));
    fireEvent.change(screen.getByLabelText("Path group name"), { target: { value: "frontend" } });
    fireEvent.change(screen.getByLabelText("Path patterns"), { target: { value: "frontend/**, package.json" } });
    fireEvent.click(screen.getByRole("button", { name: "Add" }));

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body).toEqual({
      settings: {
        labels: {
          unclear: "needs planning before it is built",
          security: "requires security review",
        },
        path_groups: {
          frontend: ["frontend/**", "package.json"],
        },
      },
    });
  });

  it("does not send a value it can see is not a number", async () => {
    const fetchImpl = await renderGeneral();
    fireEvent.change(screen.getByLabelText("Unplanned backlog work"), { target: { value: "autonomous" } });
    fireEvent.change(screen.getByLabelText("Unplanned tasks per sprint"), { target: { value: "lots" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Enter a whole number.")).toBeInTheDocument();
    expect(saves(fetchImpl)).toHaveLength(0);
  });
});

describe("General: the API's refusal", () => {
  it("shows beside the field it is about, and nothing else", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = reply(400, {
      error: "Spend limit exceeds project ceiling",
      code: "invalid_request",
      field: "cost_limit_per_task_usd",
    });
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "9999" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    const message = await screen.findByText("Spend limit exceeds project ceiling.");
    const input = screen.getByLabelText("Spend per task");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input.getAttribute("aria-describedby")).toContain(message.id);
    expect(message.closest(".setting-row")).toContainElement(input);
    expect(screen.getByLabelText("Spend per sprint")).not.toHaveAttribute("aria-invalid");
    // Editing the field clears its message.
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "1" } });
    expect(screen.queryByText(/Spend limit exceeds/)).toBeNull();
  });

  it("shows an error that names no field next to Save", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = reply(500, { error: "Internal error. See the dashboard log.", code: "internal_error" });
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "1" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Internal error. See the dashboard log.");
    expect(screen.getByLabelText("Spend per task")).not.toHaveAttribute("aria-invalid");
    // What was typed is kept.
    expect(screen.getByLabelText("Spend per task")).toHaveValue("1");
  });
});

describe("Workflow tab", () => {
  async function renderWorkflow(routes = settingsRoutes()) {
    const fetchImpl = createFakeFetch(routes);
    renderApp(WORKFLOW, fetchImpl);
    await screen.findByRole("table", { name: "Steps of the workflow" });
    return fetchImpl;
  }

  /** Done now and then, so it is under More. */
  function openAnotherWorkflow() {
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Use another workflow" }));
  }

  function rowsOf(table) {
    return within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent));
  }

  it("is a tab of the same page", async () => {
    await renderWorkflow();
    const tabs = screen.getByRole("navigation", { name: "Project settings" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveTextContent("Workflow");
    expect(document.querySelector(".engine")).toBeNull();
  });

  it("says who does each step, where each of its ends leads, who answers a gate and what it holds", async () => {
    await renderWorkflow();
    const rows = rowsOf(screen.getByRole("table", { name: "Steps of the workflow" }));
    expect(rows).toEqual([
      ["Develop", "Developer", "Done to Test", ""],
      ["Test", "./venv/bin/python -m unittest", "Passed to Review, failed to Develop with its output", ""],
      ["Review", "Code reviewer", "Approved to Merge approval, denied or steered to Develop with its output", ""],
      ["Merge approval", "Foreman, set by Approvals: Merges", "Approved to Merge, denied or steered to Develop with its output", ""],
      ["Merge", "Foreman", "Merged to Done, conflict or failed to Develop with its output", "Merge"],
    ]);
  });

  it("says in words that a step freezes what it commits and how many visits it may have", async () => {
    await renderWorkflow(settingsRoutes({ workflow: PLANNED, workflows: [PLANNED] }));
    const table = screen.getByRole("table", { name: "Steps of the workflow" });
    const plan = within(table).getByRole("row", { name: /^Plan/ });
    expect(plan).toHaveTextContent("Freezes the files it commits");
    expect(plan).toHaveTextContent("At most 3 visits");
    // A step with neither says nothing of them.
    const develop = within(table).getByRole("row", { name: /^Develop/ });
    expect(develop).not.toHaveTextContent(/freezes|visit/);
    expect(within(table).getByRole("row", { name: /^Test/ })).not.toHaveTextContent(/freezes|visit/);
  });

  it("says a single visit in the singular", async () => {
    const once = { ...PLANNED, steps: PLANNED.steps.map((step) => (step.id === "develop" ? { ...step, max_visits: 1 } : step)) };
    await renderWorkflow(settingsRoutes({ workflow: once, workflows: [once] }));
    const table = screen.getByRole("table", { name: "Steps of the workflow" });
    expect(within(table).getByRole("row", { name: /^Develop/ })).toHaveTextContent("At most 1 visit");
    expect(within(table).getByRole("row", { name: /^Develop/ })).not.toHaveTextContent("visits");
  });

  it("names a user at a gate that the project's Approvals gives to a user", async () => {
    await renderWorkflow(settingsRoutes({ effective: { merge_approval: "human" } }));
    const table = screen.getByRole("table", { name: "Steps of the workflow" });
    expect(within(table).getByRole("row", { name: /^Merge approval/ })).toHaveTextContent("A user");
  });

  it("shows other steps and outcomes for a different workflow", async () => {
    await renderWorkflow(settingsRoutes({ workflow: LIGHT }));
    const rows = rowsOf(screen.getByRole("table", { name: "Steps of the workflow" }));
    expect(rows.map((row) => row[0])).toEqual(["Draft", "Plan approval", "Ship"]);
    expect(rows[1][1]).toBe("A user, set by Approvals: Plans");
    expect(rows[2][2]).toBe("The last step");
    expect(screen.getByRole("heading", { name: /Light Review/ })).toBeInTheDocument();
    expect(screen.queryByText("Review")).toBeNull();
  });

  it("states what the merge requires, each with who must have established it", async () => {
    await renderWorkflow();
    const table = screen.getByRole("table", { name: "What the merge requires" });
    expect(rowsOf(table)).toEqual([
      ["Tests pass at the commit being merged", "Engine ran", "the commit that is merged"],
      ["Code review approves that same commit", "Agent said", "the commit that is merged"],
      ["Acceptance criteria marked met", "Agent said", "the commit that is merged"],
    ]);
  });

  it("says so when the merge requires nothing, and when the guard is off", async () => {
    await renderWorkflow(settingsRoutes({ workflow: LIGHT }));
    expect(screen.queryByRole("table", { name: "What the merge requires" })).toBeNull();
    expect(screen.getByText("The merge requires no test and no review.")).toBeInTheDocument();
    cleanup();
    await renderWorkflow(settingsRoutes({ workflow: { ...DEVELOPMENT, requirements_enforced: false } }));
    expect(screen.getByText(/completion guard is off/)).toBeInTheDocument();
  });

  it("lists the roles with what each does, its backend and model", async () => {
    await renderWorkflow();
    const table = screen.getByRole("table", { name: "Roles in this workflow" });
    expect(rowsOf(table)).toEqual([
      ["Developer", "Writes code, tests, and documentation for assigned tasks", "Claude Code", "Project default"],
      ["Code Reviewer", "Reviews completed work and returns APPROVE, DENY, or STEER", "Claude Code", "claude-sonnet-5-5"],
    ]);
  });

  it("asks for confirmation before changing the workflow, then changes it through the API", async () => {
    const fetchImpl = await renderWorkflow();
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    openAnotherWorkflow();
    const dialog = await screen.findByRole("dialog", { name: "Use another workflow" });
    const choose = await within(dialog).findByRole("option", { name: "Light Review" });
    // The current workflow is not offered.
    expect(within(dialog).queryByRole("option", { name: "Standard Development" })).toBeNull();
    expect(within(dialog).getByRole("button", { name: "Use this workflow" })).toBeDisabled();
    fireEvent.change(within(dialog).getByLabelText("Workflow"), { target: { value: choose.value } });
    expect(within(dialog).getByText(/Draft, then Plan approval, then Ship/)).toBeInTheDocument();
    expect(within(dialog).getByText(/Tasks already underway are not moved/)).toBeInTheDocument();
    // Nothing has changed yet.
    expect(saves(fetchImpl)).toHaveLength(0);

    fetchImpl.routes[WORKFLOW_URL] = LIGHT;
    fireEvent.click(within(dialog).getByRole("button", { name: "Use Light Review" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body).toEqual({ workflow_id: "light" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(await screen.findByRole("heading", { name: /Light Review/ })).toBeInTheDocument();
  });

  it("changes nothing when the confirmation is cancelled", async () => {
    const fetchImpl = await renderWorkflow();
    openAnotherWorkflow();
    const dialog = await screen.findByRole("dialog", { name: "Use another workflow" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(saves(fetchImpl)).toHaveLength(0);
  });

  it("shows the API's refusal in the dialog and keeps it open", async () => {
    const fetchImpl = await renderWorkflow();
    fetchImpl.routes[SAVE_URL] = reply(400, { error: "There is no workflow 'light'.", code: "invalid_request", field: "workflow_id" });
    openAnotherWorkflow();
    const dialog = await screen.findByRole("dialog", { name: "Use another workflow" });
    await within(dialog).findByRole("option", { name: "Light Review" });
    fireEvent.change(within(dialog).getByLabelText("Workflow"), { target: { value: "light" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Use Light Review" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("There is no workflow 'light'.");
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});

describe("General: what is rarely changed", () => {
  it("reads the rarely changed values and saves the project's own fields beside its settings", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    expect(screen.getByLabelText("Merges land on")).toHaveValue("main");
    expect(screen.getByLabelText("Cut a reviewed change after")).toHaveValue("16000");
    expect(screen.queryByLabelText("Criteria judge")).toBeNull();

    fireEvent.change(screen.getByLabelText("Merges land on"), { target: { value: "develop" } });
    fireEvent.change(screen.getByLabelText("Specification file"), { target: { value: "docs/spec.md" } });
    fireEvent.change(screen.getByLabelText("Cut a reviewed change after"), { target: { value: "120000" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body).toEqual({
      default_branch: "develop",
      spec_path: "docs/spec.md",
      settings: { review_diff_max_chars: 120000 },
    });
  });

  it("sends no empty settings object when only a project field changed, and refuses an empty branch", async () => {
    const fetchImpl = await renderGeneral();
    fetchImpl.routes[SAVE_URL] = settingsPayload();
    fireEvent.change(screen.getByLabelText("Merges land on"), { target: { value: " " } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Name the branch merges land on.")).toBeInTheDocument();
    expect(saves(fetchImpl)).toHaveLength(0);

    fireEvent.change(screen.getByLabelText("Merges land on"), { target: { value: "trunk" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(saves(fetchImpl)).toHaveLength(1));
    expect(saves(fetchImpl)[0].body).toEqual({ default_branch: "trunk" });
  });
});

describe("General: working copies", () => {
  const section = () => screen.getByRole("region", { name: /Working copies/ });

  it("counts the tasks' copies against the limit and says what each is for", async () => {
    await renderGeneral();
    await within(section()).findByRole("table");
    expect(section()).toHaveTextContent("Working copies 2");
    expect(section()).toHaveTextContent("at most 4");
    const rows = within(section()).getAllByRole("row").slice(1);
    expect(within(rows[0]).getByRole("link", { name: "FOR-13" })).toHaveAttribute("href", "/dashboard/tasks/task-for-13");
    expect(rows[0]).toHaveTextContent("In use, task in progress");
    expect(rows[1]).toHaveTextContent("Unused");
    expect(rows[2]).toHaveTextContent("Where merges land");
    expect(rows[2]).toHaveTextContent("Always kept");
  });

  it("removes the unused ones, says how many, and reads the list again", async () => {
    const routes = settingsRoutes();
    routes[PRUNE_URL] = () => {
      routes[COPIES_URL] = { ...COPIES, worktrees: COPIES.worktrees.filter((entry) => entry.slug !== "FOR-10") };
      return { ok: "pruned", removed: [copy("FOR-10")], kept: [] };
    };
    await renderGeneral(routes);
    await within(section()).findByRole("table");
    fireEvent.click(within(section()).getByRole("button", { name: "Remove unused" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Removed 1 working copy.");
    await waitFor(() => expect(section()).toHaveTextContent("Working copies 1"));
    // Removing is its own action: it does not save the form.
    expect(screen.getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("names an unused copy that was kept for the work it holds", async () => {
    const routes = settingsRoutes();
    routes[PRUNE_URL] = { ok: "pruned", removed: [], kept: [{ ...copy("FOR-10"), holds: "1 commit on no branch (abc1234 feat: x)" }] };
    await renderGeneral(routes);
    await within(section()).findByRole("table");
    fireEvent.click(within(section()).getByRole("button", { name: "Remove unused" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Nothing removed. Kept FOR-10: it holds 1 commit on no branch (abc1234 feat: x).",
    );
  });

  it("says when there was nothing to remove, and shows a refusal", async () => {
    const routes = settingsRoutes();
    routes[PRUNE_URL] = { ok: "pruned", removed: [], kept: [] };
    await renderGeneral(routes);
    await within(section()).findByRole("table");
    fireEvent.click(within(section()).getByRole("button", { name: "Remove unused" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Nothing to remove");
    routes[PRUNE_URL] = reply(400, { error: "git worktree remove failed", code: "invalid_request" });
    fireEvent.click(within(section()).getByRole("button", { name: "Remove unused" }));
    expect(await within(section()).findByRole("alert")).toHaveTextContent("git worktree remove failed.");
  });

  it("keeps Working copies and This machine outside the settings form", async () => {
    await renderGeneral();
    const form = screen.getByRole("button", { name: "Save changes" }).closest("form");
    expect(form).not.toBeNull();
    expect(form).not.toContainElement(screen.getByRole("region", { name: /Working copies/ }));
    expect(form).not.toContainElement(screen.getByRole("region", { name: "This machine" }));
  });

  it("disables Remove unused when every working copy is in use", async () => {
    const routes = settingsRoutes();
    routes[COPIES_URL] = { ...COPIES, worktrees: COPIES.worktrees.filter((entry) => entry.slug !== "FOR-10") };
    await renderGeneral(routes);
    await within(section()).findByRole("table");
    expect(within(section()).getByRole("button", { name: "Remove unused" })).toBeDisabled();
  });
});

describe("General: a background refresh", () => {
  it("keeps what is being typed when the same settings are read again", async () => {
    const fetchImpl = await renderGeneral();
    const reads = () => fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === SETTINGS_URL).length;
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "42" } });
    const before = reads();
    // Coming back to the tab reads everything again (app/useLiveData).
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
    await waitFor(() => expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled());
    expect(screen.getByLabelText("Spend per task")).toHaveValue("42");
  });
});

describe("General: zero-limit display and unsaved-tab guard", () => {
  it("shows max_live_worktrees 0 as empty because empty means no limit", async () => {
    await renderGeneral(settingsRoutes({ effective: { max_live_worktrees: 0 } }));
    expect(screen.getByLabelText("Unfinished working copies")).toHaveValue("");
  });

  it("asks before switching away from General when edits are unsaved", async () => {
    await renderGeneral();
    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "42" } });
    fireEvent.click(within(screen.getByRole("navigation", { name: "Project settings" })).getByRole("link", { name: "Workflow" }));

    const dialog = await screen.findByRole("dialog", { name: "Discard unsaved settings?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Keep editing" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByLabelText("Spend per task")).toHaveValue("42");

    fireEvent.click(within(screen.getByRole("navigation", { name: "Project settings" })).getByRole("link", { name: "Workflow" }));
    const confirm = await screen.findByRole("dialog", { name: "Discard unsaved settings?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Discard changes" }));
    expect(await screen.findByRole("table", { name: "Steps of the workflow" })).toBeInTheDocument();
  });
});
