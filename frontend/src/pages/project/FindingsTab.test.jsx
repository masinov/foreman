import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { on, workspacePayload } from "../../testing/workspaceFixture";

const PAGE = "/dashboard/projects/foreman/findings";
const listUrl = (query = "state=open%2Copen_again") => `GET /api/v1/projects/foreman/findings?${query}${query ? "&" : ""}brief=true&limit=50&offset=0`;
const FINDINGS_URL = listUrl();
// Every state: what the tests of decided findings look at.
const ALL_URL = listUrl("");
const ALL_PAGE = `${PAGE}?state=all`;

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

/** What the API answers: a list has no long texts, and says how many of its matches wait. */
function listOf(items, canDecide = true) {
  const waiting = items.filter((item) => !item.decision);
  const first = waiting.filter((item) => ["S1", "S2"].includes(item.severity)).length;
  return {
    project_id: "foreman",
    counts: { open: 2, open_again: 0, being_fixed: 0, fixed: 0, closed_by_hand: 0, declined: 1 },
    to_decide: { first, later: waiting.length - first },
    findings: items.map(({ detail: _detail, evidence: _evidence, ...row }) => row),
    total: items.length,
    can_decide: canDecide,
  };
}

function findingsRoutes(items = [F1, F2, F3], { canDecide = true } = {}) {
  const ws = workspacePayload();
  ws.projects[0].backlog = 4;
  ws.projects[0].open_findings = 2;
  return {
    "GET /api/v1/workspace": ws,
    [FINDINGS_URL]: listOf(items.filter((item) => !item.decision), canDecide),
    [ALL_URL]: listOf(items, canDecide),
    "GET /api/v1/projects/foreman/findings/FOR-F1": {
      ...F1,
      sighting_list: [
        { timestamp: on("11-12"), source: "agent", reported_by: "developer", found_task_key: "FOR-11" },
      ],
      duplicates: [],
      can_decide: canDecide,
    },
    "GET /api/v1/projects/foreman/findings/FOR-F3": { ...F3, can_decide: canDecide },
  };
}

function calls(fetchImpl, method, urlPrefix) {
  return fetchImpl.calls.filter((c) => c.method === method && c.url.startsWith(urlPrefix));
}

async function renderFindings(path = PAGE, routes = findingsRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp(path, fetchImpl);
  await screen.findByRole("table", { name: "Decide first" });
  return { ...utils, fetchImpl };
}

const opened = () => screen.getByRole("complementary", { name: "The opened finding" });
const open = (item) => fireEvent.click(screen.getByRole("link", { name: item.title }));
const more = (key, name) => {
  fireEvent.click(within(opened()).getByRole("button", { name: `Actions for ${key}` }));
  fireEvent.click(screen.getByRole("menuitem", { name }));
};
const address = () => decodeURIComponent(window.location.search);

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
    await renderFindings(PAGE, routes);
    const tabs = screen.getByRole("navigation", { name: "Backlog" });
    expect(within(tabs).getByRole("link", { name: "Tasks 4" })).toHaveAttribute("href", "/dashboard/projects/foreman/backlog");
    const findingsTab = within(tabs).getByRole("link", { name: "Findings 2" });
    expect(findingsTab).toHaveAttribute("aria-current", "page");
    // The title takes the project's name once it has loaded: wait for it.
    await waitFor(() => expect(document.title).toBe("Findings · Foreman · Foreman"));

    // Switching tabs updates the pathname while keeping the Backlog page heading in place.
    fireEvent.click(within(tabs).getByRole("link", { name: "Tasks 4" }));
    expect(await screen.findByRole("searchbox", { name: "Filter the backlog" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/dashboard/projects/foreman/backlog");
  });

  it("begins with the S1 and S2 to decide, one line each, and leaves the decided to All states", async () => {
    const later = finding("f-4", "FOR-F4", "A word is wrong", { severity: "S3", state: "open_again", state_words: "open again" });
    const { fetchImpl } = await renderFindings(PAGE, findingsRoutes([F1, F2, later, F3]));
    const first = screen.getByRole("region", { name: "Decide first 2" });
    expect(within(first).getAllByRole("row").slice(1).map((row) => within(row).getByRole("link").textContent)).toEqual([F1.title, F2.title]);
    const row = within(first).getAllByRole("row")[1];
    for (const words of ["FOR-F1", "S1", "Escape", "2 sightings", "Developer", "12 Nov"]) expect(within(row).getByText(words)).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "When there is time 1" })).getByText("Open again")).toBeInTheDocument();
    expect(screen.queryByText("FOR-F3")).toBeNull();
    expect(calls(fetchImpl, "GET", "/api/v1/projects/foreman/findings").map((call) => `GET ${call.url}`)).toEqual([FINDINGS_URL]);

    fireEvent.change(screen.getByRole("combobox", { name: "Filter by state" }), { target: { value: "all" } });
    const decided = await screen.findByRole("region", { name: "Decided 1" });
    expect(within(decided).getByText("Declined")).toBeInTheDocument();
    expect(within(decided).queryByRole("checkbox", { name: /^Select: / })).toBeNull();
    expect(address()).toBe("?state=all");
  });

  it("says when nothing waits, and leads to the rest", async () => {
    const routes = findingsRoutes([F3]);
    routes[ALL_URL] = listOf([F3]);
    renderApp(PAGE, createFakeFetch(routes));
    expect(await screen.findByText(/No finding to decide/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("link", { name: "Look in all states" }));
    expect(await screen.findByRole("region", { name: "Decided 1" })).toBeInTheDocument();
  });

  it("filters by state, severity, escapes only, and search, all kept in the address", async () => {
    const routes = findingsRoutes();
    const both = "state=open%2Copen_again&severity=S1%2CS2";
    routes[listUrl(both)] = listOf([F1, F2]);
    routes[listUrl(`${both}&only_escapes=true`)] = listOf([F1]);
    routes[listUrl(`${both}&only_escapes=true&q=payload`)] = listOf([F1]);
    const { fetchImpl } = await renderFindings(`${PAGE}?state=open,open_again&severity=S1,S2`, routes);
    expect(screen.getByRole("combobox", { name: "Filter by state" })).toHaveValue("open,open_again");
    expect(screen.getByRole("combobox", { name: "Filter by severity" })).toHaveValue("S1,S2");

    fireEvent.click(screen.getByRole("button", { name: "Only escapes" }));
    await waitFor(() => expect(screen.queryByText("FOR-F2")).toBeNull());
    expect(await screen.findByText("FOR-F1")).toBeInTheDocument();
    const steps = window.history.length;
    fireEvent.change(screen.getByRole("searchbox", { name: "Filter findings" }), { target: { value: " payload" } });
    await waitFor(() => expect(address()).toBe("?state=open,open_again&severity=S1,S2&only_escapes=1&q=payload"));
    // What is typed is no step to go back to, and what is opened later keeps the filters.
    expect(window.history.length).toBe(steps);
    open(await screen.findByRole("link", { name: F1.title }).then(() => F1));
    expect(address()).toBe("?state=open,open_again&severity=S1,S2&only_escapes=1&q=payload&finding=FOR-F1");
    expect(calls(fetchImpl, "GET", "/api/v1/projects/foreman/findings?").some((call) => call.url.includes("q=payload"))).toBe(true);
  });

  it("opens beside the list with all that is known of it, and is closed by Escape and by going back", async () => {
    await renderFindings();
    const steps = window.history.length;
    open(F1);
    expect(address()).toBe("?finding=FOR-F1");
    expect(opened()).toHaveFocus();
    expect(screen.getByRole("link", { name: F1.title })).toHaveAttribute("aria-current", "true");
    const panel = within(opened());
    expect(await panel.findByText("AssertionError at line 42")).toBeInTheDocument();
    // Its text, its evidence, its facts and its buttons are one block.
    expect(opened().querySelectorAll(".section")).toHaveLength(1);
    expect(within(panel.getByRole("region", { name: "Evidence" })).getByText("AssertionError at line 42")).toBeInTheDocument();
    const facts = within(panel.getByText("foreman/api/app.py").closest("dl"));
    for (const words of ["Open", "12 Nov, Developer"]) expect(facts.getByText(words)).toBeInTheDocument();
    expect(facts.getByText(/FOR-11/)).toBeInTheDocument();
    const escape = panel.getByRole("region", { name: "Escape" });
    for (const words of ["Waiting for the fix and the check", "FOR-10", "tests", "Test empty request body"]) {
      expect(within(escape).getByText(words)).toBeInTheDocument();
    }
    // The list is still there, and another one takes the opened one's place.
    open(F2);
    expect(window.history.length).toBe(steps + 1);
    fireEvent.keyDown(opened(), { key: "Escape" });
    expect(screen.queryByRole("complementary", { name: "The opened finding" })).toBeNull();
    expect(screen.getByRole("link", { name: F2.title })).toHaveFocus();

    open(F1);
    act(() => window.history.back());
    await waitFor(() => expect(screen.queryByRole("complementary", { name: "The opened finding" })).toBeNull());
  });

  it("says a title once when the text begins with it, and never the text in the list", async () => {
    const whole = `${"The sender retries. ".repeat(12)}These are its last words.`;
    const cut = finding("f-1", "FOR-F1", `${whole.slice(0, 100)}…`, { detail: whole, source: "review", reported_by: "code_reviewer" });
    const byName = finding("f-2", "FOR-F2", "Reported by a person", { source: "person", reported_by: "ana_b" });
    const routes = findingsRoutes([cut, byName]);
    routes["GET /api/v1/projects/foreman/findings/FOR-F1"] = { ...cut, sighting_list: [], duplicates: [] };
    await renderFindings(PAGE, routes);
    expect(screen.getByText("ana_b")).toBeInTheDocument();
    expect(screen.queryByText(/These are its last words/)).toBeNull();
    open(cut);
    expect(await within(opened()).findByText(/These are its last words/)).toBeInTheDocument();
    expect(within(opened()).queryByText(cut.title)).toBeNull();
  });

  it("opens one the list does not have, and says why when there is none", async () => {
    const { unmount } = await renderFindings(`${PAGE}?finding=FOR-F3`);
    expect(await within(opened()).findByText(/Declined: Intentional spacing\./)).toBeInTheDocument();
    expect(opened()).not.toHaveFocus();
    unmount();
    const routes = findingsRoutes();
    routes["GET /api/v1/projects/foreman/findings/FOR-F9"] = reply(404, { error: "Finding not found: FOR-F9.", code: "not_found" });
    await renderFindings(`${PAGE}?finding=FOR-F9`, routes);
    expect(await within(opened()).findByRole("alert")).toHaveTextContent("Finding not found: FOR-F9.");
  });

  it("picks every finding of a group", async () => {
    await renderFindings();
    const all = screen.getByRole("checkbox", { name: "Select all: Decide first" });
    fireEvent.click(screen.getByRole("checkbox", { name: `Select: FOR-F1 ${F1.title}` }));
    expect(all.indeterminate).toBe(true);
    fireEvent.click(all);
    expect(screen.getByText("2 selected")).toBeInTheDocument();
    fireEvent.click(all);
    expect(screen.queryByRole("button", { name: "Accept as one task" })).toBeNull();
  });

  it("accepts several selected findings into one new fix task and never offers an existing task", async () => {
    const routes = findingsRoutes();
    routes["POST /api/v1/projects/foreman/findings/accept"] = {
      task: { id: "task-fix-1", task_key: "FOR-99", title: "Fix crash and word", status: "todo" },
      findings: [],
      notes: ["FOR-F1's missing check is a criterion of the new task."],
    };
    const { fetchImpl } = await renderFindings(PAGE, routes);
    fireEvent.click(screen.getByRole("checkbox", { name: `Select: FOR-F1 ${F1.title}` }));
    fireEvent.click(screen.getByRole("checkbox", { name: `Select: FOR-F2 ${F2.title}` }));

    expect(screen.getByText("2 selected")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Accept as one task" }));
    const dialog = await screen.findByRole("dialog", { name: "Accept 2 findings" });
    expect(within(dialog).queryByLabelText(/existing task/i)).toBeNull();

    fireEvent.change(within(dialog).getByLabelText("Task title (optional)"), { target: { value: "Fix crash and word" } });
    fireEvent.change(within(dialog).getByLabelText("Labels (optional)"), { target: { value: "unclear, urgent" } });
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

    const { fetchImpl } = await renderFindings(ALL_PAGE, routes);
    open(F1);

    // Report finding
    fireEvent.click(screen.getByRole("button", { name: "Report finding" }));
    const reportDialog = await screen.findByRole("dialog", { name: "Report finding" });
    fireEvent.change(within(reportDialog).getByLabelText(/^Title/), { target: { value: "New person report" } });
    fireEvent.click(within(reportDialog).getByRole("button", { name: "Report finding" }));
    expect(await screen.findByText("Reported FOR-F4.")).toBeInTheDocument();

    // Decline refusal stays inline in dialog
    fireEvent.click(within(opened()).getByRole("button", { name: "Decline FOR-F1" }));
    const declineDialog = await screen.findByRole("dialog", { name: "Decline FOR-F1" });
    fireEvent.change(within(declineDialog).getByLabelText(/^Why it is declined/), { target: { value: "Not a bug" } });
    fireEvent.click(within(declineDialog).getByRole("button", { name: "Decline finding" }));
    expect(await within(declineDialog).findByRole("alert")).toHaveTextContent("A reason is required to decline a finding.");
    fireEvent.click(within(declineDialog).getByRole("button", { name: "Keep it as it is" }));

    // Mark duplicate
    more("FOR-F1", "Mark duplicate");
    const dupDialog = await screen.findByRole("dialog", { name: "Mark FOR-F1 duplicate" });
    fireEvent.change(within(dupDialog).getByLabelText(/^Duplicate of/), { target: { value: "FOR-F2" } });
    fireEvent.click(within(dupDialog).getByRole("button", { name: "Mark duplicate" }));
    expect(await screen.findByText("Marked FOR-F1 duplicate of FOR-F2.")).toBeInTheDocument();

    // Correct severity
    more("FOR-F1", "Correct severity");
    const sevDialog = await screen.findByRole("dialog", { name: "Correct severity of FOR-F1" });
    fireEvent.change(within(sevDialog).getByLabelText("Severity"), { target: { value: "S3" } });
    fireEvent.click(within(sevDialog).getByRole("button", { name: "Save severity" }));
    expect(await screen.findByText("Updated FOR-F1 to S3.")).toBeInTheDocument();

    // Undo on decided finding
    open(F3);
    fireEvent.click(screen.getByRole("button", { name: "Undo decision on FOR-F3" }));
    expect(await screen.findByText("Undid decision on FOR-F3.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/findings/f-3/undo")).toHaveLength(1);
  });

  it("hides all decision and escape controls when can_decide is false", async () => {
    await renderFindings(PAGE, findingsRoutes([F1], { canDecide: false }));
    expect(screen.queryByRole("button", { name: "Report finding" })).toBeNull();
    expect(screen.queryAllByRole("checkbox")).toHaveLength(0);
    expect(screen.queryByRole("button", { name: /^Accept / })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Undo / })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Actions for / })).toBeNull();

    open(F1);
    expect(await screen.findByText("Waiting for the fix and the check")).toBeInTheDocument();
    for (const name of [/^Accept /, /^Decline /, /^Actions for /]) expect(screen.queryByRole("button", { name })).toBeNull();
    expect(screen.queryByRole("button", { name: "Edit escape" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Record check" })).toBeNull();
  });

  it("offers caught_by_review in the escape log dialog", async () => {
    await renderFindings(PAGE, findingsRoutes([F1]));
    open(F1);
    fireEvent.click(await screen.findByRole("button", { name: "Edit escape" }));
    const dialog = await screen.findByRole("dialog", { name: "Escape log for FOR-F1" });
    const select = within(dialog).getByLabelText("Missed by");
    expect(
      within(select).getByRole("option", {
        name: "A review already caught it, in a finding that did not stop the merge",
      }),
    ).toHaveValue("caught_by_review");
  });

  it("offers Undo alone on a duplicate, whose state is the one of the finding it repeats", async () => {
    const F9 = finding("f-9", "FOR-F9", "The same again", { decision: "duplicate", duplicate_of: { id: "f-1", finding_key: "FOR-F1", title: F1.title } });
    await renderFindings(ALL_PAGE, findingsRoutes([F1, F9]));
    expect(screen.queryByRole("checkbox", { name: /FOR-F9/ })).toBeNull();
    open(F9);
    expect(within(opened()).getByRole("button", { name: "Undo decision on FOR-F9" })).toBeInTheDocument();
    for (const name of [/^Accept /, /^Decline /]) expect(within(opened()).queryByRole("button", { name })).toBeNull();
  });

  it("clears an escape set by mistake", async () => {
    const routes = findingsRoutes([F1]);
    routes["POST /api/v1/projects/foreman/findings/f-1/escape"] = F1;
    const { fetchImpl } = await renderFindings(PAGE, routes);
    open(F1);
    fireEvent.click(await screen.findByRole("button", { name: "Clear escape" }));
    expect(await screen.findByText("Cleared the escape of FOR-F1.")).toBeInTheDocument();
    const [call] = calls(fetchImpl, "POST", "/api/v1/projects/foreman/findings/f-1/escape");
    expect(call.body).toEqual({ clear: ["introduced_by", "missed_by", "missing_check"] });
  });
});
