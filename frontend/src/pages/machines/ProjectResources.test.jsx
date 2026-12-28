import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import {
  ANOTHER, by, CAP, CLUSTER, madeByTask, MERGE, note, PROJECT_RESOURCES_URL, projectResources, RESOURCE_NOTES_URL, resource, resourceRoutes, STAGING,
} from "../../testing/resourcesFixture"; // prettier-ignore
import { MEMBER_SESSION } from "../../testing/workspaceFixture";

const RESOURCES = "/dashboard/machines/resources";
const LIST = `${RESOURCES}?project=foreman`;
const pageOf = (name) => `${RESOURCES}/${name}?project=foreman`;
const STAGING_PAGE = pageOf("staging");
/** The tab beside Waits; the workspace's bar has a Resources of its own. */
const resourcesTab = () => within(screen.getByRole("navigation", { name: "Resources" })).getByRole("link", { name: "Resources" });

const table = (name = "Resources") => screen.findByRole("table", { name });
const row = (within_, name) => within(within_).getByRole("link", { name }).closest("tr");
const cells = (tr) => within(tr).getAllByRole("cell").map((cell) => cell.textContent);
const fact = (term) => screen.getByText(term, { selector: "dt" }).nextElementSibling;
const posts = (fetchImpl) => fetchImpl.calls.filter((call) => call.method === "POST");
/** What the page does on its own timer, or when the project's stream says something changed. */
async function readAgain() {
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
}

beforeEach(() => window.localStorage.clear());

describe("a project's Resources", () => {
  it("shows its own, the server's and the workers', with how many, who holds and who waits", async () => {
    renderApp(LIST, createFakeFetch(resourceRoutes()));
    const list = await table();
    expect(cells(row(list, "Merge"))).toEqual(["Merge", "This project", "Foreman", "1", "Free", "Nobody", "8 min in 3 waits", ""]);
    expect(cells(row(list, "cluster"))).toEqual(
      ["cluster", "Server", "A manager outside (slurm at hpc-1)", "not counted", "Not recorded", "Nobody", "", ""],
    ); // prettier-ignore
    expect(cells(row(list, "Claude Code steps")).slice(1, 4)).toEqual(["Server", "Foreman", "4"]);
    expect(cells(row(list, "gpu")).slice(1, 4)).toEqual(["Worker box", "Foreman", "2"]);
    expect(within(list).getByRole("link", { name: "gpu" })).toHaveAttribute("href", `${RESOURCES}/gpu?worker=box&project=foreman`);

    const staging = row(list, "staging");
    const [, , , , held, waiting] = within(staging).getAllByRole("cell");
    expect(held).toHaveTextContent(/^FOR-13 Test, since /);
    expect(within(held).getByRole("link", { name: "FOR-13" })).toHaveAttribute("href", "/dashboard/tasks/t-FOR-13");
    expect(within(waiting).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      expect.stringMatching(/^Another project, since /),
      expect.stringMatching(/^FOR-14 Review, since /),
    ]);
    await waitFor(() => expect(document.title).toBe("Resources · Foreman"));
  });

  it("names nothing of a hold by another project, and links to nothing", async () => {
    renderApp(LIST, createFakeFetch(resourceRoutes()));
    const held = within(row(await table(), "Claude Code steps")).getAllByRole("cell")[4];
    expect(held).toHaveTextContent(/^Another project, since \S+$/);
    expect(within(held).queryByRole("link")).toBeNull();
  });

  it("says a task is no longer there instead of linking to it", async () => {
    const gone = { ...STAGING, held_by: [by("FOR-13", { task_key: null, task_title: null, step: null })] };
    renderApp(LIST, createFakeFetch(resourceRoutes({ resources: projectResources({ uses: [gone] }) })));
    const held = within(row(await table(), "staging")).getAllByRole("cell")[4];
    expect(held).toHaveTextContent(/^A task no longer there, since /);
    expect(within(held).queryByRole("link")).toBeNull();
  });

  it("shows how long each kept steps waiting this sprint, and in the tab Waits which did longest", async () => {
    renderApp(LIST, createFakeFetch(resourceRoutes()));
    const list = await table();
    expect(within(list).getByRole("columnheader", { name: "Waited this sprint" })).toBeInTheDocument();
    expect(cells(row(list, "staging")).at(-2)).toBe("42 min in 6 waits");
    expect(within(row(list, "gpu")).getAllByRole("cell").at(-2)).toBeEmptyDOMElement();

    fireEvent.click(screen.getByRole("link", { name: "Waits" }));
    const waits = await table("How long each resource kept steps waiting this sprint");
    expect(screen.getByRole("link", { name: "Waits" })).toHaveAttribute("aria-current", "page");
    expect(within(waits).getAllByRole("row").slice(1).map(cells)).toEqual([
      ["staging", "Server", "1", "6", "42 min"],
      ["Merge", "This project", "1", "3", "8 min"],
    ]);
    fireEvent.click(screen.getByRole("button", { name: "Workers" }));
    expect(screen.getByText("No step has waited for one of these this sprint.")).toBeInTheDocument();
    fireEvent.click(resourcesTab());
    expect(within(await table()).getByRole("link", { name: "gpu" })).toBeInTheDocument();
  });

  it("says no sprint is active instead of that nothing waited", async () => {
    const none = { ...MERGE, waited_this_sprint: null };
    renderApp(`${LIST}&tab=waits`, createFakeFetch(resourceRoutes({ resources: { resources: [none], uses: [], of_workers: [], caps: [] } })));
    expect(await screen.findByText(/^No sprint is active\./)).toBeInTheDocument();
    fireEvent.click(resourcesTab());
    expect(within(await table()).queryByRole("columnheader", { name: "Waited this sprint" })).toBeNull();
  });

  it("opens a row in place to show the order", async () => {
    renderApp(LIST, createFakeFetch(resourceRoutes()));
    const toggle = within(await table()).getByRole("button", { name: "Who holds staging and who waits, in order" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const order = screen.getByRole("table", { name: "Who holds staging and who waits, in order" });
    const rows = within(order).getAllByRole("row").slice(1);
    expect(rows.map((tr) => cells(tr).slice(0, 2))).toEqual([
      ["Holds", "FOR-13 Title of FOR-13"],
      ["1st waiting", "Another project"],
      ["2nd waiting", "FOR-14 Title of FOR-14"],
    ]);
    expect(screen.getByText("The staging environment")).toBeInTheDocument();
  });

  it("says in an opened row who made it and how to remove it, or that neither is recorded", async () => {
    const made = { ...STAGING, made_by: madeByTask("FOR-7"), remove_how: "terraform destroy", remove_how_words: "terraform destroy" };
    renderApp(LIST, createFakeFetch(resourceRoutes({ resources: projectResources({ uses: [made, CLUSTER] }) })));
    const open = (name) => fireEvent.click(screen.getByRole("button", { name: `Who holds ${name} and who waits, in order` }));
    await table();
    open("staging");
    expect(fact("Made by")).toHaveTextContent(/^FOR-7 Title of FOR-7$/);
    expect(within(fact("Made by")).getByRole("link")).toHaveAttribute("href", "/dashboard/tasks/t-FOR-7");
    expect(fact("How to remove it")).toHaveTextContent("terraform destroy");
    open("staging");
    open("cluster");
    expect(fact("Made by")).toHaveTextContent("Not known");
    expect(fact("How to remove it")).toHaveTextContent("Not recorded");
  });

  it("shows what an agent reported and waits for an owner to confirm, and who confirmed it once done", async () => {
    const reported = resource("demo-db", {
      place: "project", project_id: "foreman", decided_by: "nobody", holders: null, made_by: madeByTask("FOR-7"),
      reported_by: "agent:developer", waits_confirmation: true,
    }); // prettier-ignore
    const confirmed = { ...reported, id: "r-2", name: "bucket", waits_confirmation: false, confirmed_by: "ana" };
    renderApp(LIST, createFakeFetch(resourceRoutes({ resources: projectResources({ resources: [MERGE, reported, confirmed] }) })));
    const list = await table();
    expect(screen.getByText(/^1 resource an agent reported waits/)).toBeInTheDocument();
    expect(row(list, "demo-db")).toHaveTextContent("Not confirmed");
    expect(row(list, "bucket")).not.toHaveTextContent("Not confirmed");
    const open = (name) => fireEvent.click(screen.getByRole("button", { name: `Who holds ${name} and who waits, in order` }));
    open("demo-db");
    expect(fact("Reported by")).toHaveTextContent("foreman resource confirm demo-db --project foreman");
    open("demo-db");
    open("bucket");
    expect(fact("Reported by")).toHaveTextContent("An agent, confirmed by ana");
  });

  it("shows those of one place, and says so when there are none", async () => {
    renderApp(LIST, createFakeFetch(resourceRoutes({ resources: projectResources({ of_workers: [] }) })));
    await table();
    fireEvent.click(screen.getByRole("button", { name: "Project" }));
    expect(within(await table()).getAllByRole("row")).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Workers" }));
    expect(screen.getByRole("button", { name: "Workers" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByText(/^No worker that may serve the project offers a resource\.$/)).toBeInTheDocument();
  });

  it("lists the merge alone while nothing else is recorded", async () => {
    renderApp(LIST, createFakeFetch(resourceRoutes({ resources: { resources: [MERGE], uses: [], of_workers: [], caps: [] } })));
    expect(within(await table()).getAllByRole("row").slice(1).map((tr) => cells(tr)[0])).toEqual(["Merge"]);
  });

  it("keeps the keyboard's place when the task it was on gives the resource back", async () => {
    const routes = resourceRoutes();
    renderApp(LIST, createFakeFetch(routes));
    const task = within(row(await table(), "staging")).getByRole("link", { name: "FOR-13" });
    task.focus();
    routes[PROJECT_RESOURCES_URL] = projectResources({ uses: [{ ...STAGING, held_by: [], waiting: [] }] });
    await readAgain();
    await waitFor(() => expect(task).not.toBeInTheDocument());
    expect(screen.getByRole("link", { name: "staging" })).toHaveFocus();
    // And when the whole row goes, the list has it.
    routes[PROJECT_RESOURCES_URL] = projectResources({ uses: [] });
    await readAgain();
    await waitFor(() => expect(screen.queryByRole("link", { name: "staging" })).toBeNull());
    expect(screen.getByRole("group", { name: "Resources" })).toHaveFocus();
  });
});

describe("a resource's page", () => {
  const REPORTED = note("FOR-N1", { given_to: { count: 2, last: null } });
  const WRONG = note("FOR-N2", { state: "reported_wrong", reported_wrong: { reason: "It resets at noon" } });
  const TIED = note("FOR-N3", { finding: { id: "f", finding_key: "FOR-F62", title: "Slow start" } });
  const KEPT = note("FOR-N4", {
    state: "kept", kept_by: "ana", ends_at: "2024-12-13T00:00:00Z", kept_for_all: true,
    written_by: { kind: "person", person: "ana", role_id: null, task_key: null, task_id: null },
  }); // prettier-ignore
  const notes = [
    KEPT, REPORTED, TIED, WRONG, note("FOR-N5", { state: "ended" }),
    note("FOR-N6", { about: { kind: "resource", id: "another", name: "gpu" } }),
  ]; // prettier-ignore

  const item = (key) => screen.getByText(`“Text of ${key}”`).closest("li");
  const actions = (key) => within(item(key)).getAllByRole("button").map((button) => button.textContent);

  it("has its facts, the order and the notes about it, kept first", async () => {
    renderApp(STAGING_PAGE, createFakeFetch(resourceRoutes({ notes })));
    expect(await screen.findByRole("heading", { level: 1, name: "staging" })).toBeInTheDocument();
    expect(fact("Where")).toHaveTextContent(/server/i);
    expect(fact("Who decides")).toHaveTextContent("Foreman");
    expect(fact("Waited this sprint")).toHaveTextContent(/^42 min in 6 waits$/);
    expect(screen.getByRole("table", { name: "Who holds staging and who waits, in order" })).toBeInTheDocument();
    const section = screen.getByRole("region", { name: "Notes about this resource" });
    await within(section).findByText("“Text of FOR-N1”");
    const shown = within(section).getAllByRole("listitem").map((li) => /Text of (FOR-N\d)/.exec(li.textContent)[1]);
    expect(shown).toEqual(["FOR-N4", "FOR-N2", "FOR-N1", "FOR-N3"]);
    expect(actions("FOR-N2")).toEqual(["Keep anyway", "Discard"]);
    expect(actions("FOR-N1")).toEqual(["Keep", "Make a fix", "Discard"]);
    expect(actions("FOR-N3")).toEqual(["Keep", "Discard"]);
    expect(actions("FOR-N4")).toEqual(["Discard"]);
    expect(item("FOR-N1")).toHaveTextContent("Reported by an agent, not kept");
    expect(item("FOR-N1")).toHaveTextContent(/by Developer in FOR-13, .* for Foreman only given to 2 steps/);
    expect(within(item("FOR-N1")).getByRole("link", { name: "FOR-13" })).toHaveAttribute("href", "/dashboard/tasks/t-FOR-13");
    expect(item("FOR-N2")).toHaveTextContent("reported wrong: “It resets at noon”");
    expect(item("FOR-N3")).toHaveTextContent("until the finding FOR-F62 is closed");
    expect(item("FOR-N4")).toHaveTextContent(/Kept by ana.*until 12 Dec 2024 for every project/);
    expect(section).toHaveTextContent("1 earlier note, discarded or ended, is kept on record.");
  });

  it("keeps, discards with a reason and makes a fix, and the focus stays on the page", async () => {
    let listed = [REPORTED];
    const routes = {
      ...resourceRoutes(),
      [RESOURCE_NOTES_URL]: () => ({ notes: listed }),
      "POST /api/v1/projects/foreman/notes/note-FOR-N1/keep": () => {
        listed = [{ ...REPORTED, state: "kept", kept_by: "ada" }];
        return { note: listed[0] };
      },
      "POST /api/v1/projects/foreman/notes/note-FOR-N1/discard": () => {
        listed = [];
        return { note: REPORTED };
      },
    };
    const fetchImpl = createFakeFetch(routes);
    renderApp(STAGING_PAGE, fetchImpl);
    const keep = await screen.findByRole("button", { name: "Keep, FOR-N1" });
    keep.focus();
    fireEvent.click(keep);
    expect(await screen.findByText("Kept by ada")).toBeInTheDocument();
    expect(item("FOR-N1")).toHaveFocus();
    expect(screen.getByText("FOR-N1 is kept.")).toBeInTheDocument();

    const discard = screen.getByRole("button", { name: "Discard, FOR-N1" });
    discard.focus();
    fireEvent.click(discard);
    const dialog = screen.getByRole("dialog", { name: "Discard FOR-N1?" });
    expect(within(dialog).getByRole("button", { name: "Discard" })).toHaveClass("button--confirm-danger");
    fireEvent.click(within(dialog).getByRole("button", { name: "Discard" }));
    expect(within(dialog).getByText("A reason is needed.")).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Why discard it"), { target: { value: "No longer true" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Discard" }));
    expect(await screen.findByText(/^No notes yet/)).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Notes about this resource" })).toHaveFocus();
    expect(posts(fetchImpl).map((call) => call.body)).toEqual([{}, { reason: "No longer true" }]);
  });

  it("files a finding from a note, and shows a refusal where it was asked", async () => {
    const url = "POST /api/v1/projects/foreman/notes/note-FOR-N1/fix";
    const routes = { ...resourceRoutes({ notes: [REPORTED] }), [url]: reply(400, { error: "It has ended", code: "invalid" }) };
    const fetchImpl = createFakeFetch(routes);
    renderApp(STAGING_PAGE, fetchImpl);
    fireEvent.click(await screen.findByRole("button", { name: "Make a fix, FOR-N1" }));
    const dialog = screen.getByRole("dialog", { name: "Make a fix of FOR-N1" });
    fireEvent.click(within(dialog).getByRole("button", { name: "File the finding" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("It has ended.");
    routes[url] = { note: REPORTED, finding: { finding_key: "FOR-F70" } };
    fireEvent.change(within(dialog).getByLabelText("Severity"), { target: { value: "S2" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "File the finding" }));
    expect(await screen.findByText("FOR-F70 is filed from FOR-N1.")).toBeInTheDocument();
    expect(posts(fetchImpl).at(-1).body).toEqual({ severity: "S2" });
  });

  it("writes a note about it; only an administrator may write one for every project", async () => {
    const written = "POST /api/v1/projects/foreman/notes";
    const routes = { ...resourceRoutes(), [written]: reply(201, { note: { note_key: "FOR-N9" } }), "GET /api/v1/session": MEMBER_SESSION };
    const fetchImpl = createFakeFetch(routes);
    renderApp(STAGING_PAGE, fetchImpl);
    fireEvent.click(await screen.findByRole("button", { name: "Write a note" }));
    const dialog = screen.getByRole("dialog", { name: "Write a note about this resource" });
    expect(within(dialog).queryByRole("checkbox")).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "Write the note" }));
    expect(within(dialog).getByText("A note needs its text.")).toBeInTheDocument();
    fireEvent.change(within(dialog).getByLabelText("Note"), { target: { value: "When it answers 503, wait." } });
    fireEvent.change(within(dialog).getByLabelText("Last day (optional)"), { target: { value: "2026-12-31" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Write the note" }));
    expect(await screen.findByText("FOR-N9 is written.")).toBeInTheDocument();
    expect(posts(fetchImpl)[0].body).toEqual({
      text: "When it answers 503, wait.", about: "resource:staging", until: "2026-12-31", kept_for_all: false,
    }); // prettier-ignore
  });

  it("finds a worker's by its worker, where the API takes no note from a person", async () => {
    renderApp(`${RESOURCES}/gpu?worker=box&project=foreman`, createFakeFetch(resourceRoutes()));
    expect(await screen.findByRole("heading", { level: 1, name: "gpu" })).toBeInTheDocument();
    expect(await screen.findByText(/^No notes yet/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Write a note" })).toBeNull();
  });

  it.each([
    ["a person", { ...madeByTask(null), kind: "person", task_id: null, task_exists: false, words: "ana" }, "ana"],
    ["a task no longer there", madeByTask("FOR-7", { task_exists: false, words: "task FOR-7, no longer there" }), "Task FOR-7, no longer there"],
    [
      "a task of another project",
      madeByTask(null, { task_id: null, project_id: null, task_exists: false, another_project: true, words: "a task of another project" }),
      "A task of another project",
    ],
  ])("says it was made by %s, without a link", async (_who, madeBy, words) => {
    const made = { ...STAGING, made_by: madeBy, remove_how: "one\ntwo", remove_how_words: "one\ntwo" };
    renderApp(STAGING_PAGE, createFakeFetch(resourceRoutes({ resources: projectResources({ uses: [made] }) })));
    await screen.findByRole("heading", { level: 1, name: "staging" });
    expect(fact("Made by").textContent).toBe(words);
    expect(within(fact("Made by")).queryByRole("link")).toBeNull();
    expect(fact("How to remove it").textContent).toBe("one\ntwo");
  });

  it("marks one an agent reported until an owner confirms it", async () => {
    const reported = { ...STAGING, reported_by: "agent:developer", waits_confirmation: true };
    const { unmount } = renderApp(STAGING_PAGE, createFakeFetch(resourceRoutes({ resources: projectResources({ uses: [reported] }) })));
    await screen.findByRole("heading", { level: 1, name: "staging" });
    expect(screen.getByText("Not confirmed")).toBeInTheDocument();
    unmount();
    renderApp(STAGING_PAGE, createFakeFetch(resourceRoutes()));
    await screen.findByRole("heading", { level: 1, name: "staging" });
    expect(screen.queryByText("Not confirmed")).toBeNull();
  });

  it("says when there is none of that name", async () => {
    renderApp(pageOf("nothing"), createFakeFetch(resourceRoutes()));
    expect(await screen.findByRole("heading", { level: 1, name: "There is no resource nothing here" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to the project’s resources" })).toHaveAttribute("href", LIST);
  });
});

describe("a hold that is not a task's step", () => {
  it("says a sprint's by its sprint, and an agent's for one command", async () => {
    const sprint = { ...by("X"), task_id: null, task_key: null, sprint_id: "sprint-56", sprint_title: "Sprint 56: engine truthfulness", step: "check" };
    const held = [sprint, by("FOR-13", { kind: "command", step: "develop" }), ANOTHER];
    renderApp(LIST, createFakeFetch(resourceRoutes({ resources: projectResources({ uses: [], caps: [{ ...CAP, held_by: held }] }) })));
    const cell = within(row(await table(), "Claude Code steps")).getAllByRole("cell")[4];
    expect(within(cell).getByRole("link", { name: "Sprint 56" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    expect(cell).toHaveTextContent(/FOR-13 Develop, one command, since/);
  });
});
