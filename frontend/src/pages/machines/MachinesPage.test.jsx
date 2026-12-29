import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp } from "../../testing/fakeApi";
import { by, GPU, note, resource, resourceRoutes, worker, WORKER_NOTES_URL } from "../../testing/resourcesFixture";
import { MEMBER_SESSION } from "../../testing/workspaceFixture";
import { seenWords, workerState } from "./workerWords";

const PAGE = "/dashboard/machines";
const cells = (tr) => within(tr).getAllByRole("cell").map((cell) => cell.textContent);
const row = (table, name) => within(table).getByRole("link", { name }).closest("tr");

beforeEach(() => window.localStorage.clear());

describe("Resources of the workspace", () => {
  it("lists each worker with what it does, what it offers and when it was last heard from", async () => {
    renderApp(PAGE, createFakeFetch(resourceRoutes()));
    const table = await screen.findByRole("table", { name: "Workers" });
    await within(table).findByText("box");
    const [, doing, projects, offers, seen] = cells(row(table, "box"));
    expect(doing).toMatch(/^Running FOR-13 Develop in Foreman, since /);
    expect([projects, offers, seen]).toEqual(["Foreman", "windows, gpu (2)", "now"]);
    expect(within(table).getByRole("link", { name: "FOR-13" })).toHaveAttribute("href", "/dashboard/tasks/t-FOR-13");
    expect(cells(row(table, "idler"))).toEqual(["idler", "Idle", "Every project", "Nothing named", "2 min ago"]);
    expect(cells(row(table, "lost"))[1]).toBe("Not seen");
    expect(cells(row(table, "new"))).toEqual(["new", "Not enrolled yet", "Every project", "Nothing named", "never"]);
    // A removed worker is on record only.
    expect(within(table).queryByRole("link", { name: "old" })).toBeNull();
    expect(screen.getByText("4 workers").closest("p")).toHaveTextContent(
      "4 workers1 on a step1 idle1 not seen1 not enrolled yet",
    );
  });

  it("has the server's and the workers' resources in a tab, naming whose task holds one", async () => {
    renderApp(PAGE, createFakeFetch(resourceRoutes()));
    const tabs = await screen.findByRole("navigation", { name: "Resources" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveTextContent("Workers");
    fireEvent.click(within(tabs).getByRole("link", { name: /^Shared resources/ }));
    const table = await screen.findByRole("table", { name: "Shared resources" });
    expect(window.location.pathname).toBe(`${PAGE}/resources`);
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveTextContent("Shared resources 4");
    const staging = cells(row(table, "staging"));
    expect(staging[4]).toMatch(/^FOR-13 Test in Foreman, since /);
    expect(staging[6]).toBe("Foreman, Other project");
    expect(cells(row(table, "Claude Code steps"))[6]).toBe("Every project");
    // A project's own are on its own page.
    expect(within(table).queryByRole("link", { name: "Merge" })).toBeNull();
    expect(within(table).getByRole("link", { name: "gpu" })).toHaveAttribute("href", `${PAGE}/resources/gpu?worker=box`);
  });

  it("says what would be there and how it comes when there is nothing yet", async () => {
    const { unmount } = renderApp(PAGE, createFakeFetch(resourceRoutes({ workers: [], shared: [] })));
    expect(await screen.findByText(/^No workers yet/)).toHaveTextContent("foreman worker add");
    unmount();
    renderApp(`${PAGE}/resources`, createFakeFetch(resourceRoutes({ workers: [], shared: [] })));
    expect(await screen.findByText(/^No shared resources yet/)).toHaveTextContent("foreman resource add");
  });

  it.each([PAGE, `${PAGE}/resources`, `${PAGE}/workers/box`, `${PAGE}/resources/staging`])(
    "tells anyone else that %s is an administrator's, and asks for nothing",
    async (address) => {
      const fetchImpl = createFakeFetch({ ...resourceRoutes(), "GET /api/v1/session": MEMBER_SESSION });
      renderApp(address, fetchImpl);
      expect(await screen.findByText(/^Only an administrator sees the server’s workers/)).toBeInTheDocument();
      expect(fetchImpl.calls.filter((call) => /\/v1\/(workers|resources)/.test(call.url))).toEqual([]);
    },
  );
});

describe("Resources narrowed to a project", () => {
  const NARROWED = `${PAGE}/resources?project=foreman`;
  const here = () => window.location.pathname + window.location.search;
  const tabs = () => within(screen.getByRole("navigation", { name: "Resources" })).getAllByRole("link");

  it.each([
    ["/dashboard/projects/foreman/resources", NARROWED],
    ["/dashboard/projects/foreman/resources?tab=waits", `${NARROWED}&tab=waits`],
    ["/dashboard/projects/foreman/resources/staging", `${PAGE}/resources/staging?project=foreman`],
    ["/dashboard/projects/foreman/resources/gpu?worker=box", `${PAGE}/resources/gpu?worker=box&project=foreman`],
  ])("is where %s leads", async (address, place) => {
    renderApp(address, createFakeFetch(resourceRoutes()));
    await waitFor(() => expect(here()).toBe(place));
    expect(await screen.findByRole("heading", { level: 1 })).toBeInTheDocument();
  });

  it("is chosen in the first row of the list, and keeps the tab", async () => {
    const other = worker("elsewhere", { project_ids: ["other"] });
    renderApp(PAGE, createFakeFetch(resourceRoutes({ workers: [worker("box"), other] })));
    const table = await screen.findByRole("table", { name: "Workers" });
    await within(table).findByText("elsewhere");
    const choice = screen.getByLabelText("Project");
    expect(choice.selectedOptions[0]).toHaveTextContent("Every project");
    fireEvent.change(choice, { target: { value: "foreman" } });
    await waitFor(() => expect(within(table).queryByText("elsewhere")).toBeNull());
    expect(here()).toBe(`${PAGE}?project=foreman`);
    expect(tabs().map((link) => link.textContent)).toEqual(["Workers 1", "Resources", "Waits"]);
    fireEvent.click(tabs()[1]);
    expect(await screen.findByRole("table", { name: "Resources" })).toBeInTheDocument();
    expect(here()).toBe(NARROWED);
  });

  it("keeps the focus on the choice, whichever list it leads to", async () => {
    renderApp(`${PAGE}/resources`, createFakeFetch(resourceRoutes()));
    await screen.findByRole("table", { name: "Shared resources" });
    const choice = screen.getByLabelText("Project");
    choice.focus();
    fireEvent.change(choice, { target: { value: "foreman" } });
    await screen.findByRole("table", { name: "Resources" });
    expect(choice).toHaveFocus();
    fireEvent.change(choice, { target: { value: "" } });
    await screen.findByRole("table", { name: "Shared resources" });
    expect(choice).toHaveFocus();
  });

  it("lets a member choose among their projects, and shows what each uses", async () => {
    const fetchImpl = createFakeFetch({ ...resourceRoutes(), "GET /api/v1/session": MEMBER_SESSION });
    renderApp(`${PAGE}/resources`, fetchImpl);
    await screen.findByText(/^Only an administrator sees the server’s workers/);
    const choice = screen.getByLabelText("Project");
    expect(choice.selectedOptions[0]).toHaveTextContent("Choose a project");
    fireEvent.change(choice, { target: { value: "foreman" } });
    expect(await screen.findByRole("table", { name: "Resources" })).toBeInTheDocument();
    expect(tabs().map((link) => link.textContent)).toEqual(["Resources", "Waits"]);
    expect(fetchImpl.calls.filter((call) => /\/v1\/(workers|resources)/.test(call.url))).toEqual([]);
  });

  it("says when there is no such project", async () => {
    renderApp(`${PAGE}/resources?project=nope`, createFakeFetch(resourceRoutes()));
    expect(await screen.findByRole("heading", { name: "There is no project nope" })).toBeInTheDocument();
  });
});

describe("a worker's page", () => {
  it("has what it does, its resources and the notes about it of every project it serves", async () => {
    const about = (id) => ({ kind: "worker", id, name: "" });
    const any = worker("idler", { resources: [] });
    const fetchImpl = createFakeFetch({
      ...resourceRoutes({ workers: [any] }),
      [WORKER_NOTES_URL("foreman")]: { notes: [note("FOR-N1", { about: about("w-idler"), state: "kept", kept_by: "ada" })] },
      [WORKER_NOTES_URL("other")]: {
        notes: [
          note("OTH-N1", { about: about("w-idler"), project_id: "other" }),
          note("OTH-N2", { about: about("w-box"), project_id: "other" }),
        ],
      },
      "POST /api/v1/projects/other/notes": { note: { note_key: "OTH-N3" } },
    });
    renderApp(`${PAGE}/workers/idler`, fetchImpl);
    const notes = await screen.findByRole("region", { name: "Notes about this machine" });
    expect(screen.getByRole("heading", { level: 1, name: "idler" })).toBeInTheDocument();
    await within(notes).findByText("“Text of OTH-N1”");
    expect(within(notes).getAllByRole("listitem").map((li) => /Text of (\S+)”/.exec(li.textContent)[1])).toEqual(["FOR-N1", "OTH-N1"]);
    expect(within(notes).getAllByRole("listitem")[1]).toHaveTextContent("for Other project only");
    expect(screen.getByText(/^None yet/)).toHaveTextContent("foreman worker change idler --resource");

    fireEvent.click(within(notes).getByRole("button", { name: "Write a note" }));
    const dialog = screen.getByRole("dialog", { name: "Write a note about this machine" });
    fireEvent.change(within(dialog).getByLabelText("Note"), { target: { value: "When it restarts, wait." } });
    fireEvent.change(within(dialog).getByLabelText("Project"), { target: { value: "other" } });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: "For every project" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Write the note" }));
    expect(await screen.findByText("OTH-N3 is written.")).toBeInTheDocument();
    expect(fetchImpl.calls.find((call) => call.method === "POST")).toMatchObject({
      url: "/api/v1/projects/other/notes",
      body: { about: "worker:idler", kept_for_all: true },
    });
  });

  it("lists its resources, says when it was removed, and when there is none of that name", async () => {
    const first = renderApp(`${PAGE}/workers/box`, createFakeFetch(resourceRoutes()));
    const table = await screen.findByRole("table", { name: "Its resources" });
    expect(cells(row(table, "gpu")).slice(0, 4)).toEqual(["gpu", "Foreman", "2", "Free"]);
    first.unmount();
    const second = renderApp(`${PAGE}/workers/old`, createFakeFetch(resourceRoutes()));
    expect(await screen.findByText(/^Removed \d+ \S+.*\.$/)).toBeInTheDocument();
    expect(screen.getByText("None: they went with the worker.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Write a note" })).toBeNull();
    second.unmount();
    renderApp(`${PAGE}/workers/nobody`, createFakeFetch(resourceRoutes()));
    expect(await screen.findByRole("heading", { level: 1, name: "There is no worker nobody" })).toBeInTheDocument();
  });
});

describe("a resource of the workspace", () => {
  it("is told apart from one of the same name at another worker", async () => {
    const other = resource("gpu", { id: "g2", place: "worker", worker_id: "w2", worker_name: "lab", holders: 8, held_by: [by("OTH-1", { project_id: "other" })] });
    renderApp(`${PAGE}/resources/gpu?worker=lab`, createFakeFetch(resourceRoutes({ shared: [GPU, other] })));
    const details = await screen.findByRole("region", { name: "Resource" });
    expect(within(details).getByText("Where").closest("div")).toHaveTextContent("lab");
    expect(screen.getByText("At once", { selector: "dt" }).closest("div")).toHaveTextContent("8");
    expect(screen.getByRole("table", { name: /^Who holds gpu/ })).toHaveTextContent("OTH-1 Title of OTH-1 in Other project");
  });
});

describe("a worker's words", () => {
  const now = new Date("2026-12-23T12:00:00Z");
  const seen = (secondsAgo, fields) => worker("w", { last_seen_at: new Date(now - secondsAgo * 1000).toISOString(), ...fields });
  it("take a worker silent for three minutes as not seen, also with a step", () => {
    expect([seenWords(seen(59), now), seenWords(seen(61), now)]).toEqual(["now", "1 min ago"]);
    expect(workerState(seen(179), now)).toBe("idle");
    expect(workerState(seen(181), now)).toBe("not_seen");
    expect(workerState(seen(181, { step: {} }), now)).toBe("not_seen");
  });
});
