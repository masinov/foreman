import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { note, resourceRoutes } from "../../testing/resourcesFixture";
import { MEMBER_SESSION, workspacePayload } from "../../testing/workspaceFixture";

const PAGE = "/dashboard/projects/foreman/notes";
const NOTES_URL = "GET /api/v1/projects/foreman/notes";
const SETTINGS_URL = "GET /api/v1/projects/foreman/settings";
const POST = "POST /api/v1/projects/foreman/notes";

const PROJECT = { kind: "project", id: null, name: null, worker_name: null };
const BOX = { kind: "worker", id: "w-box", name: "box", worker_name: null };
const STAGING = { kind: "resource", id: "resource-staging", name: "staging", worker_name: null };
const GPU = { kind: "resource", id: "resource-gpu", name: "gpu", worker_name: "box" };
const CODEX = { kind: "backend", id: "codex", name: "codex", worker_name: null };
const BY_ANA = { kind: "person", person: "ana", role_id: null, task_key: null, task_id: null };

const WRONG = note("FOR-N1", {
  state: "reported_wrong", about: CODEX, reported_wrong: { reason: "It resets when Codex says", role_id: "code_reviewer" },
}); // prettier-ignore
const REPORTED = note("FOR-N2", { about: STAGING, given_to: { count: 2, last: null } });
const TIED = note("FOR-N3", { about: BOX, finding: { id: "f", finding_key: "FOR-F62", title: "Slow start" } });
const KEPT = note("FOR-N4", { about: PROJECT, state: "kept", kept_by: "ana", written_by: BY_ANA });
const SHARED = note("FOR-N5", {
  about: GPU, state: "kept", kept_by: "ana", kept_at: "2024-12-05T10:00:00Z", kept_for_all: true, ends_at: "2024-12-13T00:00:00Z",
}); // prettier-ignore
const GONE = note("FOR-N6", { about: PROJECT, state: "discarded", discarded: { by: "ana", reason: "No longer true", at: "2024-12-05T10:00:00Z" } });
const ENDED = note("FOR-N7", { about: PROJECT, state: "ended" });
const ALL = [WRONG, REPORTED, TIED, KEPT, SHARED, GONE, ENDED];

function notesRoutes({ notes = ALL, canDecide = true, settings = {}, waiting = 3 } = {}) {
  const workspace = workspacePayload();
  Object.assign(workspace.projects[0], { backlog: 4, open_findings: 1, backlog_needs_you: waiting, notes_to_decide: waiting });
  return {
    ...resourceRoutes(),
    "GET /api/v1/workspace": workspace,
    [NOTES_URL]: { project_id: "foreman", notes, waiting_for_a_person: waiting, can_decide: canDecide },
    [SETTINGS_URL]: { effective: { notes: true, note_acceptance: "reported", max_notes_per_step: 8, ...settings } },
  };
}

const region = (name) => screen.findByRole("region", { name });
const keys = (within_) => within(within_).getAllByRole("listitem").map((li) => /Text of (FOR-N\d)/.exec(li.textContent)[1]);
const item = (key) => screen.getByText(`“Text of ${key}”`).closest("li");
const actions = (key) => within(item(key)).queryAllByRole("button").map((button) => button.textContent);
const posts = (fetchImpl) => fetchImpl.calls.filter((call) => call.method === "POST");

async function open(options) {
  const routes = notesRoutes(options);
  const fetchImpl = createFakeFetch(routes);
  renderApp(PAGE, fetchImpl);
  await screen.findByRole("heading", { level: 1, name: "Backlog" });
  return { routes, fetchImpl };
}

beforeEach(() => window.localStorage.clear());

describe("the Notes tab", () => {
  it("is a tab of the Backlog, and its amber count is what waits", async () => {
    await open();
    const tabs = screen.getByRole("navigation", { name: "Backlog, findings and notes" });
    const tab = await within(tabs).findByRole("link", { name: "Notes 3" });
    expect(tab).toHaveAttribute("href", PAGE);
    expect(tab).toHaveAttribute("aria-current", "page");
    expect(within(tab).getByText("3")).toHaveClass("tabs__count--attention");
    expect(within(tabs).getByText("1")).not.toHaveClass("tabs__count--attention");
    const node = within(screen.getByRole("navigation", { name: "Foreman" })).getByRole("link", { name: /^Backlog/ });
    expect(node).toHaveTextContent("3");
    expect(node).toHaveAttribute("aria-current", "page");
    await waitFor(() => expect(document.title).toBe("Notes · Foreman · Foreman"));
  });

  it("has what waits first with its actions, then the kept, each with what is known of it", async () => {
    await open();
    expect(keys(await region("Reported, waiting for you 3"))).toEqual(["FOR-N1", "FOR-N2", "FOR-N3"]);
    expect(keys(await region("Kept 2"))).toEqual(["FOR-N4", "FOR-N5"]);
    expect(actions("FOR-N1")).toEqual(["Keep anyway", "Discard"]);
    expect(actions("FOR-N2")).toEqual(["Keep", "Make a fix", "Discard"]);
    expect(actions("FOR-N3")).toEqual(["Keep", "Discard"]);
    expect(actions("FOR-N4")).toEqual(["Discard"]);

    expect(item("FOR-N1")).toHaveTextContent("Reported wrong · hidden from steps until you decide");
    expect(item("FOR-N1")).toHaveTextContent(/about the backend Codex · .*reported wrong by Code reviewer: “It resets when Codex says”/);
    expect(item("FOR-N2")).toHaveTextContent("Reported by an agent · not kept");
    expect(item("FOR-N2")).toHaveTextContent(
      /about the resource staging · by Developer in FOR-13, .* · for this project’s steps that hold it · given to 2 steps/,
    );
    expect(within(item("FOR-N2")).getByRole("link", { name: "staging" })).toHaveAttribute("href", "/dashboard/projects/foreman/resources/staging");
    expect(within(item("FOR-N2")).getByRole("link", { name: "FOR-13" })).toHaveAttribute("href", "/dashboard/tasks/t-FOR-13");
    expect(item("FOR-N3")).toHaveTextContent(/about the machine box .* until the finding FOR-F62 is closed · for this project’s steps on box/);
    expect(within(item("FOR-N3")).getByRole("link", { name: "FOR-F62" })).toHaveAttribute("href", "/dashboard/projects/foreman/findings?q=FOR-F62");
    expect(item("FOR-N4")).toHaveTextContent(/Kept by ana.*about the project · by ana, .* · for this project’s steps · given to no step yet/);
    expect(item("FOR-N5")).toHaveTextContent(/about the resource gpu of box .* kept 5 Dec 2024 · until 12 Dec 2024 · for every project’s steps that hold it/);
    expect(within(item("FOR-N5")).getByRole("link", { name: "gpu" })).toHaveAttribute("href", "/dashboard/projects/foreman/resources/gpu?worker=box");
  });

  it("keeps what was discarded or has ended behind a line that opens, with nothing to do", async () => {
    await open();
    const line = await screen.findByRole("button", { name: "2 earlier notes, discarded or ended, kept on record" });
    expect(screen.queryByText("“Text of FOR-N6”")).toBeNull();
    fireEvent.click(line);
    expect(item("FOR-N6")).toHaveTextContent(/Discarded by ana.*discarded: “No longer true”/);
    expect(item("FOR-N7")).toHaveTextContent("Ended");
    expect(actions("FOR-N6")).toEqual([]);
  });

  it("offers nothing to a person who may not decide", async () => {
    await open({ canDecide: false });
    await region("Reported, waiting for a person 3");
    for (const key of ["FOR-N1", "FOR-N2", "FOR-N3", "FOR-N4", "FOR-N5"]) expect(actions(key)).toEqual([]);
    expect(screen.queryByRole("button", { name: "Write a note" })).toBeNull();
  });

  it("links a machine only for an administrator, whose page it is", async () => {
    const routes = notesRoutes({ notes: [TIED] });
    const { unmount } = renderApp(PAGE, createFakeFetch(routes));
    expect(await screen.findByRole("link", { name: "box" })).toHaveAttribute("href", "/dashboard/machines/workers/box");
    unmount();
    renderApp(PAGE, createFakeFetch({ ...routes, "GET /api/v1/session": MEMBER_SESSION }));
    await screen.findByText("“Text of FOR-N3”");
    expect(screen.queryByRole("link", { name: "box" })).toBeNull();
  });

  it("shows those about one kind of thing, and says so when there are none", async () => {
    await open({ notes: [REPORTED, KEPT] });
    await region("Kept 1");
    fireEvent.click(screen.getByRole("button", { name: "Resources" }));
    expect(screen.getByRole("button", { name: "Resources" })).toHaveAttribute("aria-pressed", "true");
    expect(await region("Reported, waiting for you 1")).toBeInTheDocument();
    expect(screen.queryByText("“Text of FOR-N4”")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Machines" }));
    expect(screen.getByText("No note is about a machine.")).toBeInTheDocument();
  });

  it("says what the project's settings do with notes", async () => {
    await open({ settings: { note_acceptance: "kept", max_notes_per_step: 3 } });
    expect(await screen.findByText("kept notes only, up to 3")).toBeInTheDocument();
    expect(screen.getByText(/^given to no step until a person keeps them/)).toBeInTheDocument();
    await screen.findByText("“Text of FOR-N2”");
    expect(item("FOR-N2")).toHaveTextContent("for this project’s steps that hold it, once it is kept");
  });

  it("says how notes are turned on where they are off", async () => {
    await open({ notes: [], settings: { notes: false }, waiting: 0 });
    expect(await screen.findByText(/^Notes are off for this project/)).toHaveTextContent("foreman config foreman --set notes=true");
    expect(screen.getByText(/^No notes yet\./)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Notes" })).toHaveAttribute("aria-current", "page");
  });

  it("keeps a note, moves the keyboard with it, and reads the counts again", async () => {
    const { routes, fetchImpl } = await open({ notes: [REPORTED], waiting: 1 });
    const keep = await screen.findByRole("button", { name: "Keep, FOR-N2" });
    routes[`${POST}/note-FOR-N2/keep`] = () => {
      Object.assign(routes, notesRoutes({ notes: [{ ...REPORTED, state: "kept", kept_by: "ada" }], waiting: 0 }));
      return { note: REPORTED };
    };
    keep.focus();
    fireEvent.click(keep);
    expect(keys(await region("Kept 1"))).toEqual(["FOR-N2"]);
    expect(item("FOR-N2")).toHaveFocus();
    expect(screen.getByText("FOR-N2 is kept.")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /^Reported/ })).toBeNull();
    // The tab and the bar's node no longer say that one waits.
    await waitFor(() => expect(screen.getByRole("link", { name: "Notes" })).toBeInTheDocument());
    const node = within(screen.getByRole("navigation", { name: "Foreman" })).getByRole("link", { name: /^Backlog/ });
    expect(node).toHaveTextContent(/^Backlog$/);
    expect(posts(fetchImpl).map((call) => call.body)).toEqual([{}]);
  });

  it("discards with a reason and makes a fix, and the focus stays in the list", async () => {
    const { routes, fetchImpl } = await open({ notes: [REPORTED, KEPT], waiting: 1 });
    routes[`${POST}/note-FOR-N2/fix`] = () => {
      const tied = { ...REPORTED, state: "kept", kept_by: "ada", finding: { id: "f", finding_key: "FOR-F70", title: "x" } };
      Object.assign(routes, notesRoutes({ notes: [tied, KEPT], waiting: 0 }));
      return { note: tied, finding: { finding_key: "FOR-F70" } };
    };
    const fix = await screen.findByRole("button", { name: "Make a fix, FOR-N2" });
    fix.focus();
    fireEvent.click(fix);
    fireEvent.click(within(screen.getByRole("dialog", { name: "Make a fix of FOR-N2" })).getByRole("button", { name: "File the finding" }));
    expect(await screen.findByText("FOR-F70 is filed from FOR-N2.")).toBeInTheDocument();
    await region("Kept 2");
    expect(item("FOR-N2")).toHaveFocus();

    routes[`${POST}/note-FOR-N2/discard`] = () => {
      Object.assign(routes, notesRoutes({ notes: [KEPT, { ...REPORTED, state: "discarded" }], waiting: 0 }));
      return { note: REPORTED };
    };
    const discard = screen.getByRole("button", { name: "Discard, FOR-N2" });
    discard.focus();
    fireEvent.click(discard);
    const dialog = screen.getByRole("dialog", { name: "Discard FOR-N2?" });
    fireEvent.change(within(dialog).getByLabelText("Why discard it"), { target: { value: "No longer true" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Discard" }));
    await region("Kept 1");
    expect(screen.getByRole("group", { name: "Notes" })).toHaveFocus();
    expect(posts(fetchImpl).map((call) => call.body)).toEqual([{ severity: "S3" }, { reason: "No longer true" }]);
  });

  it("shows a refusal in place", async () => {
    const { routes } = await open({ notes: [REPORTED] });
    routes[`${POST}/note-FOR-N2/keep`] = reply(400, { error: "It has ended", code: "invalid" });
    fireEvent.click(await screen.findByRole("button", { name: "Keep, FOR-N2" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("It has ended.");
  });

  it("writes a note about what the person picks, for every project only where it may be shared", async () => {
    const { routes, fetchImpl } = await open();
    routes[POST] = reply(201, { note: { note_key: "FOR-N9" } });
    fireEvent.click(await screen.findByRole("button", { name: "Write a note" }));
    const dialog = screen.getByRole("dialog", { name: "Write a note" });
    const about = within(dialog).getByLabelText("About");
    await within(about).findByRole("option", { name: "Resource staging" });
    await within(about).findByRole("option", { name: "Machine box" });
    // Neither a revoked worker, nor a worker's resource, nor a cap on a backend's steps: the API takes none.
    const offered = within(about).getAllByRole("option").map((option) => option.value);
    expect(offered).toEqual([
      "project", "worker:box", "worker:idler", "worker:lost", "worker:new",
      "resource:merge", "resource:cluster", "resource:staging", "backend:claude_code", "backend:codex", "backend:agy",
    ]); // prettier-ignore
    expect(within(dialog).queryByRole("checkbox")).toBeNull();
    fireEvent.change(about, { target: { value: "resource:staging" } });
    fireEvent.click(within(dialog).getByRole("checkbox", { name: "For every project" }));
    fireEvent.change(within(dialog).getByLabelText("Note"), { target: { value: "When it answers 503, wait." } });
    // Ticked and then written about the project: it stays the project's.
    fireEvent.change(about, { target: { value: "project" } });
    await act(async () => fireEvent.click(within(dialog).getByRole("button", { name: "Write the note" })));
    expect(await screen.findByText("FOR-N9 is written.")).toBeInTheDocument();
    expect(posts(fetchImpl)[0].body).toEqual({ text: "When it answers 503, wait.", about: "project", kept_for_all: false });
  });
});
