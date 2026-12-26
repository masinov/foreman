import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { on, workspacePayload } from "../../testing/workspaceFixture";

const FINDINGS_URL = "GET /api/v1/projects/foreman/findings?limit=50&offset=0";

function finding(id, key, title, overrides = {}) {
  return {
    id,
    project_id: "foreman",
    finding_key: key,
    title,
    detail: null,
    severity: "S2",
    evidence: null,
    path: null,
    source: "agent",
    reported_by: "developer",
    found_at: { task: null, run_id: null, commit: null, reviewed_commit: null },
    came_back_from: null,
    state: "open",
    state_words: "open",
    decision: null,
    task: null,
    duplicate_of: null,
    decline_reason: null,
    decided_by: null,
    decided_at: null,
    sightings: 0,
    created_at: on("11-12"),
    escape: {
      introduced_by: null,
      missed_by: null,
      missed_by_words: null,
      missing_check: null,
      built_by_role: null,
      reviewed_by_role: null,
      kind: null,
      is_escape: false,
      counted: true,
      reason: null,
      closed: null,
      waits_for: [],
      check: null,
    },
    ...overrides,
  };
}

const F1 = finding("f-1", "FOR-F1", "Null pointer on empty payload", {
  severity: "S1",
  detail: "Crashes when body is empty.",
  evidence: "AssertionError at line 42",
  path: "foreman/api/app.py",
  sightings: 2,
  escape: {
    introduced_by: "FOR-10",
    missed_by: "tests",
    missed_by_words: "tests",
    missing_check: "Test empty request body",
    built_by_role: "developer",
    reviewed_by_role: "code_reviewer",
    kind: "escape",
    is_escape: true,
    counted: true,
    reason: null,
    closed: false,
    waits_for: ["fix", "check"],
    check: null,
  },
});

const F2 = finding("f-2", "FOR-F2", "Stale error word in API response", {
  severity: "S2",
});

const F3 = finding("f-3", "FOR-F3", "Minor spacing nit", {
  severity: "S4",
  state: "declined",
  state_words: "declined",
  decision: "declined",
  decline_reason: "Intentional spacing.",
  decided_by: "mario",
  decided_at: on("11-11"),
});

function findingsRoutes(items = [F1, F2, F3], { canDecide = true } = {}) {
  const ws = workspacePayload();
  ws.projects[0].backlog = 4;
  ws.projects[0].open_findings = 2;
  return {
    "GET /api/v1/workspace": ws,
    [FINDINGS_URL]: {
      project_id: "foreman",
      counts: { open: 2, open_again: 0, being_fixed: 0, fixed: 0, closed_by_hand: 0, declined: 1 },
      findings: items,
      total: items.length,
      can_decide: canDecide,
    },
    "GET /api/v1/projects/foreman/findings/f-1": {
      ...F1,
      sighting_list: [
        { timestamp: on("11-12"), source: "agent", reported_by: "developer", found_task_key: "FOR-11" },
      ],
      duplicates: [],
      can_decide: canDecide,
    },
  };
}

function calls(fetchImpl, method, urlPrefix) {
  return fetchImpl.calls.filter((c) => c.method === method && c.url.startsWith(urlPrefix));
}

async function renderFindings(path = "/dashboard/projects/foreman/findings", routes = findingsRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp(path, fetchImpl);
  await screen.findByRole("table", { name: "Findings" });
  return { ...utils, fetchImpl };
}

describe("the Findings tab", () => {
  it("shares the Backlog page with two tabs and keeps the active tab in the address", async () => {
    const routes = {
      ...findingsRoutes(),
      "GET /api/v1/projects/foreman/backlog?limit=25&offset=0": {
        project_id: "foreman",
        backlog_id: "foreman-backlog",
        triage: "human",
        foreman: { starts: false, limit: 5, started: 0, ready: 0 },
        counts: { filed: 0, accepted: 0, declined: 0 },
        tasks: [],
        total: 0,
      },
      "GET /api/v1/projects/foreman/sprints?status=active&status=planned&order=queue": { sprints: [], total: 0 },
    };
    await renderFindings("/dashboard/projects/foreman/findings", routes);
    const tabs = screen.getByRole("navigation", { name: "Backlog, findings and notes" });
    expect(within(tabs).getByRole("link", { name: "Backlog 4" })).toHaveAttribute("href", "/dashboard/projects/foreman/backlog");
    const findingsTab = within(tabs).getByRole("link", { name: "Findings 2" });
    expect(findingsTab).toHaveAttribute("aria-current", "page");
    // The title takes the project's name once it has loaded: wait for it.
    await waitFor(() => expect(document.title).toBe("Findings · Foreman · Foreman"));

    // Switching tabs updates the pathname while keeping the Backlog page heading in place.
    fireEvent.click(within(tabs).getByRole("link", { name: "Backlog 4" }));
    expect(await screen.findByRole("searchbox", { name: "Filter the backlog" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/dashboard/projects/foreman/backlog");
  });

  it("filters by state, severity, escapes only, and search", async () => {
    const routes = findingsRoutes();
    routes["GET /api/v1/projects/foreman/findings?state=open%2Copen_again&severity=S1%2CS2&limit=50&offset=0"] = {
      project_id: "foreman",
      counts: {},
      findings: [F1, F2],
      total: 2,
      can_decide: true,
    };
    routes["GET /api/v1/projects/foreman/findings?state=open%2Copen_again&severity=S1%2CS2&only_escapes=true&limit=50&offset=0"] = {
      project_id: "foreman",
      counts: {},
      findings: [F1],
      total: 1,
      can_decide: true,
    };
    const { fetchImpl } = await renderFindings(
      "/dashboard/projects/foreman/findings?state=open,open_again&severity=S1,S2",
      routes,
    );
    expect(screen.queryByText("FOR-F3")).toBeNull();
    expect(screen.getByRole("combobox", { name: "Filter by state" })).toHaveValue("open,open_again");
    expect(screen.getByRole("combobox", { name: "Filter by severity" })).toHaveValue("S1,S2");

    const escapesToggle = screen.getByRole("button", { name: "Only escapes" });
    fireEvent.click(escapesToggle);
    expect(await waitFor(() => screen.queryByText("FOR-F2"))).toBeNull();
    expect(screen.getByText("FOR-F1")).toBeInTheDocument();
    expect(
      calls(fetchImpl, "GET", "/api/v1/projects/foreman/findings").some((c) => c.url.includes("only_escapes=true")),
    ).toBe(true);
  });

  it("opens a row in place and loads detail, evidence, sightings, and escape actions", async () => {
    await renderFindings();
    fireEvent.click(screen.getByRole("button", { name: F1.title }));
    expect(await screen.findByText("AssertionError at line 42")).toBeInTheDocument();
    expect(screen.getByText("foreman/api/app.py")).toBeInTheDocument();
    expect(screen.getByText("Waiting for the fix and the check")).toBeInTheDocument();
    expect(screen.getByText("Missing check: Test empty request body")).toBeInTheDocument();
    expect(screen.getByText(/FOR-11/)).toBeInTheDocument();
  });

  it("says in the row what the list says of a finding, and opens from its menu to the whole text", async () => {
    const whole = `${"The sender retries. ".repeat(12)}These are its last words.`;
    const cut = finding("f-1", "FOR-F1", `${whole.slice(0, 100)}…`, { detail: whole, source: "review", reported_by: "code_reviewer", sightings: 2 });
    const byName = finding("f-2", "FOR-F2", "Reported by a person", { source: "person", reported_by: "ana_b" });
    const routes = findingsRoutes([cut, byName]);
    routes["GET /api/v1/projects/foreman/findings/f-1"] = { ...cut, sighting_list: [], duplicates: [] };
    await renderFindings("/dashboard/projects/foreman/findings", routes);
    const [row, second] = screen.getAllByRole("row").slice(1);
    for (const words of ["FOR-F1", "S2", "Open", "2 sightings", "Code reviewer"]) expect(within(row).getByText(words)).toBeInTheDocument();
    expect(within(second).getByText("ana_b")).toBeInTheDocument();
    expect(screen.queryByText(/These are its last words/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Actions for FOR-F1" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Open finding" }));
    expect(await screen.findByText(/These are its last words/)).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: cut.title })).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(screen.getByRole("button", { name: "Actions for FOR-F1" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Close finding" }));
    expect(screen.queryByText(/These are its last words/)).toBeNull();
  });

  it("accepts several selected findings into one new fix task and never offers an existing task", async () => {
    const routes = findingsRoutes();
    routes["POST /api/v1/projects/foreman/findings/accept"] = {
      task: { id: "task-fix-1", task_key: "FOR-99", title: "Fix crash and word", status: "todo" },
      findings: [],
      notes: ["FOR-F1's missing check is a criterion of the new task."],
    };
    const { fetchImpl } = await renderFindings("/dashboard/projects/foreman/findings", routes);
    fireEvent.click(screen.getByRole("checkbox", { name: `Select: FOR-F1 ${F1.title}` }));
    fireEvent.click(screen.getByRole("checkbox", { name: `Select: FOR-F2 ${F2.title}` }));

    expect(screen.getByText("2 selected")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Accept as one task" }));
    const dialog = await screen.findByRole("dialog", { name: "Accept 2 findings" });
    expect(within(dialog).queryByLabelText(/existing task/i)).toBeNull();

    fireEvent.change(within(dialog).getByLabelText("Task title"), { target: { value: "Fix crash and word" } });
    fireEvent.change(within(dialog).getByLabelText("Labels"), { target: { value: "unclear, urgent" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create fix task" }));

    expect(await screen.findByText(/Accepted 2 findings into FOR-99/)).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/findings/accept")[0].body).toEqual({
      findings: ["f-1", "f-2"],
      title: "Fix crash and word",
      labels: ["unclear", "urgent"],
    });
  });

  it("supports decline, duplicate, severity, undo, report, and shows server refusals inline", async () => {
    const routes = findingsRoutes();
    routes["POST /api/v1/projects/foreman/findings/f-1/decline"] = reply(400, {
      error: "A reason is required to decline a finding.",
      code: "invalid_request",
    });
    routes["POST /api/v1/projects/foreman/findings/f-1/duplicate"] = {
      ...F1,
      decision: "duplicate",
      duplicate_of: { id: "f-2", finding_key: "FOR-F2", title: F2.title },
    };
    routes["POST /api/v1/projects/foreman/findings/f-1/severity"] = { ...F1, severity: "S3" };
    routes["POST /api/v1/projects/foreman/findings/f-3/undo"] = { ...F3, state: "open", state_words: "open", decision: null };
    routes["POST /api/v1/projects/foreman/findings"] = reply(201, {
      sighting: false,
      finding: { ...F2, finding_key: "FOR-F4", title: "New person report" },
    });

    const { fetchImpl } = await renderFindings("/dashboard/projects/foreman/findings", routes);

    // Report finding
    fireEvent.click(screen.getByRole("button", { name: "Report finding" }));
    const reportDialog = await screen.findByRole("dialog", { name: "Report finding" });
    fireEvent.change(within(reportDialog).getByLabelText(/^Title/), { target: { value: "New person report" } });
    fireEvent.click(within(reportDialog).getByRole("button", { name: "Report finding" }));
    expect(await screen.findByText("Reported FOR-F4.")).toBeInTheDocument();

    // Decline refusal stays inline in dialog
    fireEvent.click(screen.getByRole("button", { name: "Actions for FOR-F1" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Decline" }));
    const declineDialog = await screen.findByRole("dialog", { name: "Decline FOR-F1" });
    fireEvent.change(within(declineDialog).getByLabelText(/^Why it is declined/), { target: { value: "Not a bug" } });
    fireEvent.click(within(declineDialog).getByRole("button", { name: "Decline finding" }));
    expect(await within(declineDialog).findByRole("alert")).toHaveTextContent("A reason is required to decline a finding.");
    fireEvent.click(within(declineDialog).getByRole("button", { name: "Keep it as it is" }));

    // Mark duplicate
    fireEvent.click(screen.getByRole("button", { name: "Actions for FOR-F1" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Mark duplicate" }));
    const dupDialog = await screen.findByRole("dialog", { name: "Mark FOR-F1 duplicate" });
    fireEvent.change(within(dupDialog).getByLabelText(/^Duplicate of/), { target: { value: "FOR-F2" } });
    fireEvent.click(within(dupDialog).getByRole("button", { name: "Mark duplicate" }));
    expect(await screen.findByText("Marked FOR-F1 duplicate of FOR-F2.")).toBeInTheDocument();

    // Correct severity
    fireEvent.click(screen.getByRole("button", { name: "Actions for FOR-F1" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Correct severity" }));
    const sevDialog = await screen.findByRole("dialog", { name: "Correct severity of FOR-F1" });
    fireEvent.change(within(sevDialog).getByLabelText("Severity"), { target: { value: "S3" } });
    fireEvent.click(within(sevDialog).getByRole("button", { name: "Save severity" }));
    expect(await screen.findByText("Updated FOR-F1 to S3.")).toBeInTheDocument();

    // Undo on decided finding
    fireEvent.click(screen.getByRole("button", { name: "Undo decision on FOR-F3" }));
    expect(await screen.findByText("Undid decision on FOR-F3.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/findings/f-3/undo")).toHaveLength(1);
  });

  it("hides all decision and escape controls when can_decide is false", async () => {
    await renderFindings("/dashboard/projects/foreman/findings", findingsRoutes([F1, F3], { canDecide: false }));
    expect(screen.queryByRole("button", { name: "Report finding" })).toBeNull();
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: /^Accept / })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Undo / })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Actions for / })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: F1.title }));
    expect(await screen.findByText("Waiting for the fix and the check")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit escape" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Record check" })).toBeNull();
  });

  it("offers caught_by_review in the escape log dialog", async () => {
    await renderFindings("/dashboard/projects/foreman/findings", findingsRoutes([F1]));
    fireEvent.click(screen.getByRole("button", { name: F1.title }));
    fireEvent.click(await screen.findByRole("button", { name: "Edit escape" }));
    const dialog = await screen.findByRole("dialog", { name: "Escape log for FOR-F1" });
    const select = within(dialog).getByLabelText("Missed by");
    expect(
      within(select).getByRole("option", {
        name: "A review already caught it, in a finding that did not stop the merge",
      }),
    ).toHaveValue("caught_by_review");
  });
});
