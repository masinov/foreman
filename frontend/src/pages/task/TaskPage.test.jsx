import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";

import { publishProjectEvent } from "../../app/projectEvents";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import {
  BUILTINS_DIFF,
  CHANGES_URL,
  changesPayload,
  CHECKS_URL,
  checksPayload,
  COMMIT,
  diffPayload,
  diffUrl,
  outputPayload,
  outputUrl,
  post,
  run,
  runItem,
  RUNS_URL,
  TASK_ID,
  TASK_URL,
  taskDetail,
  taskRoutes,
} from "../../testing/taskFixture";
import { engine, on, workspacePayload } from "../../testing/workspaceFixture";
import { actionsFor, TASK_ACTIONS } from "./TaskActions";

/** The More menu depends on the engine, which arrives with the workspace. */
const workKnown = () => screen.findByRole("button", { name: "Project: Foreman. Change project" });

const TITLE = "Make the test step report what happened";
const BASE = `/dashboard/tasks/${TASK_ID}`;

async function renderTask(path = BASE, routes = taskRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp(path, fetchImpl);
  await screen.findByRole("heading", { level: 1, name: TITLE });
  return { ...utils, fetchImpl };
}

function calls(fetchImpl, method, url) {
  return fetchImpl.calls.filter((call) => call.method === method && `${call.method} ${call.url}` === `${method} ${url}`);
}

const postCalls = (fetchImpl, action) => fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === post(action));
const taskReads = (fetchImpl) => calls(fetchImpl, "GET", TASK_URL.slice(4)).length;

function decision() {
  return screen.queryByRole("region", { name: /\?$|^Blocked/ });
}

/** The facts under the title, each on its own: distance parts them. */
/** The details column: the task's own facts, how it runs, and what it fixes, reported and made. */
const detailsColumn = () => screen.findByRole("complementary", { name: "Details and overrides" });
/** The last row of a step on Overview: where the task is, or its latest attempt. */
const stepRow = async (label) => within(await screen.findByRole("table", { name: "Steps" })).getAllByText(label).pop().closest("tr");

describe("the task page header", () => {
  it("stays in place when the tab changes: nothing above the tab is drawn or read again", async () => {
    const { fetchImpl } = await renderTask();
    const title = screen.getByRole("heading", { level: 1, name: TITLE });
    const before = taskReads(fetchImpl);
    for (const [tab, path] of [["Activity", `${BASE}/activity`], ["Checks", `${BASE}/checks`], ["Overview", BASE]]) {
      fireEvent.click(within(screen.getByRole("navigation", { name: "Task" })).getByRole("link", { name: tab }));
      await waitFor(() => expect(window.location.pathname).toBe(path));
      // The same element, not a new one that looks the same.
      expect(screen.getByRole("heading", { level: 1, name: TITLE })).toBe(title);
    }
    expect(taskReads(fetchImpl)).toBe(before);
  });


  it.each([BASE, `${BASE}/timeline`, `${BASE}/changes`, `${BASE}/checks`, `${BASE}/activity`])("is the same at %s", async (path) => {
    await renderTask(path);
    // The title and its actions: the task's facts are on Overview.
    expect(screen.getByRole("heading", { level: 1, name: TITLE })).toBeInTheDocument();
    expect(document.querySelector(".title-row .facts")).toBeNull();
    expect(screen.getByRole("button", { name: "Edit" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "More" })).toHaveAttribute("aria-haspopup", "menu");
    const tabs = screen.getByRole("navigation", { name: "Task" });
    expect(within(tabs).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
      BASE,
      `${BASE}/timeline`,
      `${BASE}/changes`,
      `${BASE}/checks`,
      `${BASE}/activity`,
    ]);
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveAttribute("href", path);
    // The tab is only its name; the figures are inside it.
    expect(within(tabs).getByRole("link", { name: /Changes/ })).toHaveTextContent(/^Changes$/);
  });

  it("puts the sprint and the task key in the path", async () => {
    await renderTask();
    const crumbs = await screen.findByRole("navigation", { name: "Where you are" });
    expect(await within(crumbs).findByRole("link", { name: /^Sprint 56/ })).toHaveAttribute(
      "href",
      "/dashboard/sprints/sprint-56",
    );
    expect(await within(crumbs).findByText("FOR-14")).toHaveAttribute("aria-current", "page");
  });

  it("names the backlog in the path for a task that is in it", async () => {
    await renderTask(BASE, taskRoutes({ task: taskDetail({ status: "todo", in_backlog: true, blocked_kind: null, awaiting_human_gate: false }) }));
    const crumbs = await screen.findByRole("navigation", { name: "Where you are" });
    expect(await within(crumbs).findByRole("link", { name: "Backlog" })).toHaveAttribute("href", "/dashboard/projects/foreman/backlog");
  });

  it("says why a task cannot be shown", async () => {
    const routes = taskRoutes();
    routes[TASK_URL] = reply(404, { error: "Task not found: task-merge", code: "not_found" });
    renderApp(BASE, createFakeFetch(routes));
    expect(await screen.findByRole("heading", { name: "This task could not be shown" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Task not found: task-merge.");
  });

  it("edits the task through PATCH and reads it again", async () => {
    const routes = taskRoutes();
    routes[`PATCH /api/v1/tasks/${TASK_ID}`] = { ok: true };
    const { fetchImpl } = await renderTask(BASE, routes);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("dialog", { name: "Edit task" });
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "A sharper title" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(calls(fetchImpl, "PATCH", `/api/v1/tasks/${TASK_ID}`)[0].body).toEqual({
      title: "A sharper title",
    });
    await waitFor(() => expect(taskReads(fetchImpl)).toBeGreaterThan(1));
  });

  it("changes a queued task's priority and what it waits for", async () => {
    const task = taskDetail({
      status: "todo",
      blocked_kind: null,
      awaiting_human_gate: false,
      workflow_current_step: null,
      priority: 0,
      depends_on_task_ids: [],
      dependencies: [],
    });
    const routes = taskRoutes({ task });
    routes[`PATCH /api/v1/tasks/${TASK_ID}`] = { ok: true };
    const { fetchImpl } = await renderTask(BASE, routes);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("dialog", { name: "Edit task" });
    fireEvent.change(within(dialog).getByLabelText("Priority (higher goes first)"), { target: { value: "2" } });
    fireEvent.click(await within(dialog).findByRole("button", { name: "Make it wait for other tasks" }));
    const boxes = within(dialog).getAllByRole("checkbox");
    // The task itself is not offered, and finished tasks are not either.
    expect(within(dialog).queryByRole("checkbox", { name: new RegExp(task.title) })).toBeNull();
    fireEvent.click(boxes[0]);
    expect(within(dialog).getByRole("button", { name: "Waits for 1 task" })).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    const body = calls(fetchImpl, "PATCH", `/api/v1/tasks/${TASK_ID}`)[0].body;
    expect(body).not.toHaveProperty("complexity");
    expect(body.priority).toBe(2);
    expect(body.depends_on_task_ids).toHaveLength(1);
    expect(body.depends_on_task_ids[0]).not.toBe(TASK_ID);
  });

  it("does not offer what a started task waits for, and refuses a priority that is not a number", async () => {
    const routes = taskRoutes();
    routes[`PATCH /api/v1/tasks/${TASK_ID}`] = { ok: true };
    const { fetchImpl } = await renderTask(BASE, routes);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("dialog", { name: "Edit task" });
    expect(within(dialog).queryByRole("button", { name: /wait/i })).toBeNull();
    fireEvent.change(within(dialog).getByLabelText("Priority (higher goes first)"), { target: { value: "soon" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByText("A whole number. Higher goes first.")).toBeInTheDocument();
    expect(calls(fetchImpl, "PATCH", `/api/v1/tasks/${TASK_ID}`)).toHaveLength(0);
  });
});

describe("the decision", () => {
  it("asks to approve the merge with the facts, and approving calls approve and reloads", async () => {
    const routes = taskRoutes();
    routes[post("approve")] = { status: "approved", next_step: "merge", engine_resident: true, message: "ignored" };
    const { fetchImpl } = await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Approve the merge into main?" });
    await waitFor(() => expect(region).toHaveTextContent("Tests passed in 1 min 54 s at b232eb1"));
    expect(region).toHaveTextContent("Review approved by sonnet-5-5, same commit");
    expect(region).toHaveTextContent("Branch is up to date with main");
    const before = taskReads(fetchImpl);
    const approve = within(region).getByRole("button", { name: "Approve merge" });
    expect(approve).toHaveClass("button--primary");
    fireEvent.click(approve);
    expect(await screen.findByRole("status")).toHaveTextContent("Approved FOR-14. Foreman goes on with Merge.");
    expect(postCalls(fetchImpl, "approve")).toHaveLength(1);
    await waitFor(() => expect(taskReads(fetchImpl)).toBeGreaterThan(before));
  });

  it("sends back with guidance through deny, and needs the guidance", async () => {
    const routes = taskRoutes();
    routes[post("deny")] = { status: "denied", next_step: "develop", engine_resident: true, message: "ignored" };
    const { fetchImpl } = await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Approve the merge into main?" });
    fireEvent.click(within(region).getByRole("button", { name: "Send back" }));
    const dialog = screen.getByRole("dialog", { name: "Send back" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Send back" }));
    expect(within(dialog).getByText("Guidance for the agent is needed.")).toBeInTheDocument();
    expect(postCalls(fetchImpl, "deny")).toHaveLength(0);
    fireEvent.change(within(dialog).getByLabelText("Guidance for the agent"), { target: { value: "Count skipped tests." } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Send back" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Sent FOR-14 back to Develop.");
    expect(postCalls(fetchImpl, "deny")[0].body).toEqual({ note: "Count skipped tests." });
  });

  it("shows a refusal as the API's sentence", async () => {
    const routes = taskRoutes();
    routes[post("approve")] = reply(409, { error: "Failed to approve: the task is not at a gate", code: "conflict" });
    await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Approve the merge into main?" });
    fireEvent.click(within(region).getByRole("button", { name: "Approve merge" }));
    expect(await within(region).findByRole("alert")).toHaveTextContent("Failed to approve: the task is not at a gate.");
  });

  it("tells a member that only an owner approves someone else's merge, in the API's sentence", async () => {
    const routes = taskRoutes();
    routes[post("approve")] = reply(403, {
      error: "Only an owner of the project or an administrator can approve a task's merge.",
      code: "not_permitted",
    });
    await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Approve the merge into main?" });
    fireEvent.click(within(region).getByRole("button", { name: "Approve merge" }));
    expect(await within(region).findByRole("alert")).toHaveTextContent(
      "Only an owner of the project or an administrator can approve a task's merge.",
    );
  });

  const SEEN = "a11ce00000000000000000000000000000000001";
  const MOVED = "d00d000000000000000000000000000000000002";
  const mergeVersion = (sha) => ({ kind: "merge_approval", branch_sha: sha, base_sha: "aaaaaaa0000", fingerprint: null, plan_run_id: null, token: sha });

  it("names the version it showed, keeps it when a reload brings another, and takes the new one only when asked", async () => {
    const head = (sha) => changesPayload({ head: { branch: "foreman/for-14", sha } });
    const routes = taskRoutes({ task: taskDetail({ gate_version: mergeVersion(SEEN) }), changes: head(SEEN) });
    let approvals = 0;
    routes[post("approve")] = () => {
      approvals += 1;
      if (approvals === 1) {
        // The branch moved under the page: the server refuses, and the page reads it again.
        routes[TASK_URL] = taskDetail({ gate_version: mergeVersion(MOVED) });
        routes[CHANGES_URL] = head(MOVED);
        return reply(409, { error: "The branch moved: you saw a11ce00, it is now at d00d000. Review the new version and decide again.", code: "version_changed" });
      }
      if (approvals === 2) return reply(409, { error: "The branch moved: you saw a11ce00, it is now at d00d000.", code: "version_changed" });
      return { status: "approved", next_step: "merge", engine_resident: true, version: mergeVersion(MOVED), version_named: true };
    };
    const { fetchImpl } = await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Approve the merge into main?" });
    expect(region).toHaveTextContent("Approving a11ce00");

    fireEvent.click(within(region).getByRole("button", { name: "Approve merge" }));
    expect(await within(region).findByRole("alert")).toHaveTextContent("The branch moved: you saw a11ce00");
    expect(postCalls(fetchImpl, "approve")[0].body).toEqual({ version: SEEN });
    // The reload brought the new head; the page still approves what it showed, and says the branch moved.
    expect(await within(region).findByText(/The branch moved since/)).toBeInTheDocument();
    expect(region).toHaveTextContent("Approving a11ce00");
    expect(region).toHaveTextContent("it is now at d00d000");

    fireEvent.click(within(region).getByRole("button", { name: "Approve merge" }));
    await waitFor(() => expect(postCalls(fetchImpl, "approve")).toHaveLength(2));
    expect(postCalls(fetchImpl, "approve")[1].body).toEqual({ version: SEEN });

    // Looking at the new version takes it, and shows its diff.
    fireEvent.click(await within(region).findByRole("button", { name: "Look at d00d000" }));
    await waitFor(() => expect(window.location.pathname).toBe(`${BASE}/changes`));
    await waitFor(() => expect(region).toHaveTextContent("Approving d00d000"));
    expect(region).not.toHaveTextContent("The branch moved since");
    fireEvent.click(within(region).getByRole("button", { name: "Approve merge" }));
    expect(await screen.findByText("Approved FOR-14 at d00d000. Foreman goes on with Merge.")).toBeInTheDocument();
    expect(postCalls(fetchImpl, "approve")[2].body).toEqual({ version: MOVED });
  });

  it("names the head the diff was read at when the Changes tab is opened", async () => {
    const DIFF_HEAD = "c0ffee1000000000000000000000000000000003";
    const routes = taskRoutes({
      task: taskDetail({ gate_version: mergeVersion(MOVED) }),
      changes: changesPayload({ head: { branch: "foreman/for-14", sha: DIFF_HEAD } }),
    });
    routes[post("approve")] = reply(409, { error: "The branch moved.", code: "version_changed" });
    const { fetchImpl } = await renderTask(`${BASE}/changes`, routes);
    const region = await screen.findByRole("region", { name: "Approve the merge into main?" });
    await waitFor(() => expect(region).toHaveTextContent("Approving c0ffee1"));
    expect(region).toHaveTextContent("The branch moved since: it is now at d00d000");
    fireEvent.click(within(region).getByRole("button", { name: "Approve merge" }));
    await waitFor(() => expect(postCalls(fetchImpl, "approve")).toHaveLength(1));
    expect(postCalls(fetchImpl, "approve")[0].body).toEqual({ version: DIFF_HEAD });
  });

  it("says which version an approval that named none was recorded against", async () => {
    const routes = taskRoutes();
    routes[post("approve")] = { status: "approved", next_step: "merge", engine_resident: true, version: mergeVersion(SEEN), version_named: false };
    await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Approve the merge into main?" });
    fireEvent.click(within(region).getByRole("button", { name: "Approve merge" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Approved FOR-14 (recorded at a11ce00). Foreman goes on with Merge.");
  });

  it("asks to approve a plan, and approving calls approve", async () => {
    const task = taskDetail({
      workflow_current_step: "plan_approval",
      gate_policy: "plan_approval",
      runs: [run("run-1", "plan", { outcome: "done", duration_ms: 12000 })],
    });
    const routes = taskRoutes({ task });
    routes[post("approve")] = { status: "approved", next_step: "develop", engine_resident: false, message: "ignored" };
    const { fetchImpl } = await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Approve this plan?" });
    expect(region).toHaveTextContent("Plan: done by sonnet-5-5 in 12 s");
    expect(within(region).getByRole("link", { name: "Read its output under Activity" })).toHaveAttribute("href", `${BASE}/activity`);
    fireEvent.click(within(region).getByRole("button", { name: "Approve plan" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Approved FOR-14. It waits at Develop until a worker runs.");
    expect(postCalls(fetchImpl, "approve")).toHaveLength(1);
  });

  const request = (fields = {}) =>
    taskDetail({
      status: "triage",
      in_backlog: true,
      awaiting_human_gate: false,
      gate_policy: null,
      blocked_kind: null,
      workflow_current_step: null,
      source: { system: "github", external_ref: "#42", url: "https://example.test/42", reporter: "ana" },
      runs: [],
      ...fields,
    });
  const SPRINTS_URL = "GET /api/v1/projects/foreman/sprints?status=active&status=planned&order=queue";
  const PLAN = "/api/v1/projects/foreman/backlog/plan";

  function backlogTaskRoutes(task) {
    const routes = taskRoutes({ task });
    routes[SPRINTS_URL] = {
      sprints: [
        { id: "sprint-56", title: "Sprint 56: engine truthfulness", status: "active" },
        { id: "sprint-57", title: "Sprint 57: next", status: "planned" },
      ],
      total: 2,
    };
    return routes;
  }

  it("a backlog task is planned into a sprint from its own page, or declined with a reason", async () => {
    const task = request();
    const routes = backlogTaskRoutes(task);
    routes[`POST ${PLAN}`] = { sprint: { id: "sprint-57", title: "Sprint 57: next" }, created_sprint: false, task_ids: [TASK_ID] };
    routes[post("decline")] = task;
    const { fetchImpl } = await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "A request: plan it into a sprint?" });
    expect(region).toHaveTextContent("Filed by ana via github on 10 Nov");
    expect(within(region).getByRole("link", { name: "#42" })).toHaveAttribute("href", "https://example.test/42");
    // Where a user plans everything there is nothing to accept.
    expect(within(region).queryByRole("button", { name: /Accept/ })).toBeNull();

    const sprint = within(region).getByRole("combobox", { name: "Sprint to plan it into" });
    await within(sprint).findByRole("option", { name: "Sprint 57: next (planned)" });
    // The sprint that is running is the one offered first.
    expect(sprint).toHaveValue("sprint-56");
    fireEvent.change(sprint, { target: { value: "sprint-57" } });
    fireEvent.click(within(region).getByRole("button", { name: "Plan" }));
    expect(await screen.findByText("Planned into Sprint 57: next.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", PLAN)[0].body).toEqual({ task_ids: [TASK_ID], sprint_id: "sprint-57" });

    fireEvent.click(within(region).getByRole("button", { name: "Decline" }));
    const dialog = screen.getByRole("dialog", { name: "Decline FOR-14" });
    fireEvent.change(within(dialog).getByLabelText("Why it is declined (optional)"), { target: { value: "Out of scope." } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Decline" }));
    expect(await screen.findByText("Declined FOR-14.")).toBeInTheDocument();
    expect(postCalls(fetchImpl, "decline")[0].body).toEqual({ reason: "Out of scope." });
  });

  it("a request can be accepted where Foreman starts backlog work on its own", async () => {
    const task = request({ foreman_starts_backlog_work: true });
    const routes = backlogTaskRoutes(task);
    routes[post("accept")] = task;
    const { fetchImpl } = await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "A request: plan it into a sprint?" });
    fireEvent.click(within(region).getByRole("button", { name: "Accept: Foreman may start it" }));
    expect(await screen.findByText("Accepted. Foreman may start it.")).toBeInTheDocument();
    expect(postCalls(fetchImpl, "accept")).toHaveLength(1);
  });

  it("backlog work that is not a request is planned the same way, with no Accept", async () => {
    const task = request({ status: "todo", foreman_starts_backlog_work: true, source: null });
    await renderTask(BASE, backlogTaskRoutes(task));
    const region = await screen.findByRole("region", { name: "Plan this into a sprint?" });
    expect(within(region).queryByRole("button", { name: /Accept/ })).toBeNull();
    expect(within(region).getByRole("button", { name: "Plan" })).toBeInTheDocument();
  });

  it("a request another system filed straight into a sprint is still accepted there", async () => {
    const task = request({ in_backlog: false });
    const routes = taskRoutes({ task });
    routes[post("accept")] = task;
    const { fetchImpl } = await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Accept this task?" });
    fireEvent.click(within(region).getByRole("button", { name: "Accept" }));
    await waitFor(() => expect(postCalls(fetchImpl, "accept")).toHaveLength(1));
  });

  it("headlines a refused merge with its first sentence and shows the rest below", async () => {
    const task = taskDetail({
      awaiting_human_gate: false,
      gate_policy: null,
      blocked_kind: "engine",
      workflow_current_step: "merge",
      blocked_reason:
        "Not merged: the tests failed. The tests failed with exit code 1. Send it back to fix the tests.",
      runs: [run("run-1", "test", { outcome: "failed" })],
    });
    await renderTask(BASE, taskRoutes({ task }));
    const region = await screen.findByRole("region", { name: "Not merged: the tests failed." });
    expect(region).toHaveTextContent("The tests failed with exit code 1. Send it back to fix the tests.");
  });

  it("says why a task is blocked; Unblock and Send back call unblock", async () => {
    const task = taskDetail({
      awaiting_human_gate: false,
      gate_policy: null,
      blocked_kind: "engine",
      workflow_current_step: "test",
      blocked_reason: "Tests failed three times.",
      runs: [run("run-1", "test", { outcome: "failed" })],
    });
    const routes = taskRoutes({ task });
    routes[post("unblock")] = task;
    const { fetchImpl } = await renderTask(BASE, routes);
    const region = await screen.findByRole("region", { name: "Blocked: Tests failed three times." });
    expect(region).toHaveTextContent("Stopped at Test");
    expect(region).toHaveTextContent("Last run: Test, failed by Foreman");
    fireEvent.click(within(region).getByRole("button", { name: "Unblock" }));
    expect(await screen.findByText("Unblocked. The task is back in the queue.")).toBeInTheDocument();
    expect(postCalls(fetchImpl, "unblock")[0].body).toEqual({ note: null });

    fireEvent.click(within(region).getByRole("button", { name: "Send back" }));
    const dialog = screen.getByRole("dialog", { name: "Send back with guidance" });
    fireEvent.change(within(dialog).getByLabelText("Guidance for the agent"), { target: { value: "Run the slow suite." } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Send back" }));
    expect(await screen.findByText("Unblocked with guidance. The task is back in the queue.")).toBeInTheDocument();
    expect(postCalls(fetchImpl, "unblock")[1].body).toEqual({ note: "Run the slow suite." });
  });

  describe("a question an agent asked", () => {
    const asked = () =>
      taskDetail({
        awaiting_human_gate: false,
        gate_policy: null,
        blocked_kind: "question",
        blocked_reason: "Waiting for an answer to a question",
        workflow_current_step: "develop",
        question: {
          question: "Which store holds it?",
          options: ["SQLite", "A file"],
          recommendation: { option: 1, why: "It is the source of truth." },
          run_id: "run-1",
          step: "develop",
          role_id: "developer",
          asked_at: "2026-11-02T14:02:00Z",
        },
        runs: [run("run-1", "develop", { outcome: "ask" })],
      });

    it("is the decision first: the question, its options, the recommendation marked, and a field for words", async () => {
      await renderTask(BASE, taskRoutes({ task: asked() }));
      const region = await screen.findByRole("region", { name: "Which store holds it?" });
      expect(region).toHaveTextContent("Developer asked this at Develop.");
      const options = within(region).getAllByRole("radio");
      expect(options.map((option) => option.closest("label").textContent)).toEqual(["1. SQLite Recommended", "2. A file"]);
      expect(region).toHaveTextContent("Recommended: option 1. It is the source of truth.");
      expect(within(region).getByLabelText("Or answer in your own words")).toBeInTheDocument();
      // Nothing to send until an option is chosen or words are written.
      expect(within(region).getByRole("button", { name: "Answer" })).toBeDisabled();
    });

    it("answers with an option", async () => {
      const task = asked();
      const routes = taskRoutes({ task });
      routes[post("answer")] = { status: "answered", message: "Answered FOR-14. Foreman goes on with Develop." };
      const { fetchImpl } = await renderTask(BASE, routes);
      const region = await screen.findByRole("region", { name: "Which store holds it?" });
      fireEvent.click(within(region).getAllByRole("radio")[1]);
      fireEvent.click(within(region).getByRole("button", { name: "Answer" }));
      expect(await screen.findByText("Answered FOR-14. Foreman goes on with Develop.")).toBeInTheDocument();
      expect(postCalls(fetchImpl, "answer")[0].body).toEqual({ option: 2, text: null });
    });

    it("answers in the person's own words, alone or beside an option", async () => {
      const routes = taskRoutes({ task: asked() });
      routes[post("answer")] = { status: "answered", message: "Answered FOR-14." };
      const { fetchImpl } = await renderTask(BASE, routes);
      const region = await screen.findByRole("region", { name: "Which store holds it?" });
      fireEvent.change(within(region).getByLabelText("Or answer in your own words"), { target: { value: " Use a file, in /var. " } });
      fireEvent.click(within(region).getByRole("button", { name: "Answer" }));
      await screen.findByText("Answered FOR-14.");
      expect(postCalls(fetchImpl, "answer")[0].body).toEqual({ option: null, text: "Use a file, in /var." });
    });

    it("clears a chosen option when it is chosen again, to answer in words alone", async () => {
      const routes = taskRoutes({ task: asked() });
      routes[post("answer")] = { status: "answered", message: "Answered FOR-14." };
      const { fetchImpl } = await renderTask(BASE, routes);
      const region = await screen.findByRole("region", { name: "Which store holds it?" });
      const first = within(region).getAllByRole("radio")[0];
      fireEvent.click(first);
      expect(first).toBeChecked();
      fireEvent.click(first);
      expect(first).not.toBeChecked();
      expect(within(region).getByRole("button", { name: "Answer" })).toBeDisabled();
      fireEvent.change(within(region).getByLabelText("Or answer in your own words"), { target: { value: "Neither." } });
      fireEvent.click(within(region).getByRole("button", { name: "Answer" }));
      await screen.findByText("Answered FOR-14.");
      expect(postCalls(fetchImpl, "answer")[0].body).toEqual({ option: null, text: "Neither." });
    });

    it("clears a chosen option with a button too, which is there only while one is chosen", async () => {
      await renderTask(BASE, taskRoutes({ task: asked() }));
      const region = await screen.findByRole("region", { name: "Which store holds it?" });
      expect(within(region).queryByRole("button", { name: "Clear the choice" })).toBeNull();
      const first = within(region).getAllByRole("radio")[0];
      fireEvent.click(first);
      fireEvent.click(within(region).getByRole("button", { name: "Clear the choice" }));
      expect(first).not.toBeChecked();
      expect(within(region).queryByRole("button", { name: "Clear the choice" })).toBeNull();
    });

    it("says why when the answer is refused", async () => {
      const routes = taskRoutes({ task: asked() });
      routes[post("answer")] = reply(400, { error: "The question has 2 options: answer with a number from 1 to 2." });
      await renderTask(BASE, routes);
      const region = await screen.findByRole("region", { name: "Which store holds it?" });
      fireEvent.click(within(region).getAllByRole("radio")[0]);
      fireEvent.click(within(region).getByRole("button", { name: "Answer" }));
      expect(await within(region).findByRole("alert")).toHaveTextContent("answer with a number from 1 to 2");
    });

    it("handles missing options cleanly and renders inline markdown in question text", async () => {
      const noOptions = asked();
      noOptions.question.options = undefined;
      noOptions.question.recommendation = null;
      noOptions.question.question = "Which `path` should **win**?";
      await renderTask(BASE, taskRoutes({ task: noOptions }));
      const heading = await screen.findByRole("heading", { level: 2, name: /Which/ });
      expect(heading).toHaveTextContent("Which path should win?");
      expect(heading.querySelector("code.markdown__inline-code")).toHaveTextContent("path");
      expect(heading.querySelector("strong")).toHaveTextContent("win");
      const region = heading.closest("section");
      expect(within(region).queryAllByRole("radio")).toHaveLength(0);
    });
  });

  it.each([
    ["running", { status: "in_progress", workflow_current_step: "develop" }],
    ["queued", { status: "todo", workflow_current_step: null }],
    ["done", { status: "done", workflow_current_step: "done" }],
  ])("is not there when the task is %s", async (_, fields) => {
    await renderTask(BASE, taskRoutes({ task: taskDetail({ awaiting_human_gate: false, gate_policy: null, blocked_kind: null, ...fields }) }));
    await screen.findByRole("heading", { name: /^Steps/ });
    expect(decision()).toBeNull();
    expect(document.querySelector(".surface")).toBeNull();
  });
});

describe("a task left part-way", () => {
  const at = "2026-11-02T14:02:00Z";
  const stepWords = async (fields) => {
    const routes = taskRoutes({ task: taskDetail({ status: "in_progress", workflow_current_step: "develop", ...fields }) });
    const view = await renderTask(BASE, routes);
    await workKnown();
    const row = await stepRow("Develop");
    const words = row.querySelectorAll("td")[1].textContent;
    view.unmount();
    return words;
  };

  it("reads Running at its step while a step of it runs, and what a user's hold makes of it", async () => {
    expect(await stepWords({ step_running: true })).toBe("Running");
    expect(await stepWords({ step_running: true, hold: { scope: "task", kind: "pause", mode: "finish_step", by: "ana", at } })).toBe(
      "Pausing here",
    );
    expect(await stepWords({ hold: { scope: "task", kind: "pause", mode: "now", by: "ana", at } })).toBe("Stopped here");
    expect(await stepWords({ hold: { scope: "sprint", kind: "block", mode: "finish_step", by: "ana", at, reason: "x" } })).toBe(
      "Blocked here",
    );
  });
});

describe("a task that waits, and one asked to run next", () => {
  const OTHER = { id: "t-other", task_key: "FOR-53", title: "x", step: "test" };
  const at = (minute) => `2026-11-11T10:0${minute}:00Z`;

  /** Render the task in progress at `develop`, with the project's worker in `state` on another task or none. */
  async function render(fields, state, other = OTHER) {
    const routes = taskRoutes({
      task: taskDetail({
        status: "in_progress",
        workflow_current_step: "develop",
        awaiting_human_gate: false,
        gate_policy: null,
        blocked_kind: null,
        ...fields,
      }),
    });
    const workspace = workspacePayload();
    workspace.projects[0].engine = engine(state, other);
    routes["GET /api/v1/workspace"] = workspace;
    await renderTask(BASE, routes);
    await workKnown();
    const row = await stepRow("Develop");
    return row.querySelectorAll("td");
  }

  it("is waiting its turn while another task runs", async () => {
    const cells = await render({}, "running");
    expect(cells[1]).toHaveTextContent("Waiting here");
    expect(cells[1].querySelector("span")).toHaveAttribute("title", "Foreman runs it after FOR-53");
    const status = screen.getByText("Status").nextElementSibling;
    expect(status).toHaveTextContent("Waiting Develop");
    expect(status.querySelector("[title]")).toHaveAttribute("title", "Foreman runs it after FOR-53");
  });

  it("says no worker runs the project, never that it was stopped", async () => {
    const cells = await render({}, "not_running", null);
    expect(cells[1]).toHaveTextContent("Waiting here");
    expect(cells[1].querySelector("span")).toHaveAttribute("title", "No worker runs this project.");
    expect(screen.getByText("Status").nextElementSibling).toHaveTextContent("Waiting Develop");
  });

  it("says Runs next in place of the Run next button until the engine starts it", async () => {
    const cells = await render({ run_next: true }, "running");
    expect(cells[1]).toHaveTextContent("Runs next");
    expect(screen.getByText("Status").nextElementSibling).toHaveTextContent("Runs next Develop");
    expect(screen.queryByRole("button", { name: "Run next" })).toBeNull();
    expect(screen.getByRole("button", { name: "Runs next" })).toBeDisabled();
  });

  it("offers Run next while nothing is asked", async () => {
    await render({ run_next: false }, "running");
    expect(screen.getByRole("button", { name: "Run next" })).toBeEnabled();
  });

  it.each([
    ["a merge conflict", [run("r1", "merge", { role_id: "_builtin:merge", outcome: "conflict", started_at: at(1) })], "Waiting here, sent back: merge conflict"],
    ["a review's steer", [run("r1", "review", { role_id: "code_reviewer", outcome: "steer", started_at: at(1) })], "Waiting here, sent back by review"],
    ["a failed test", [run("r1", "test", { outcome: "fail", started_at: at(1) })], "Waiting here, tests failed"],
  ])("says why the step was returned to after %s", async (_, runs, words) => {
    expect((await render({ runs }, "running"))[1]).toHaveTextContent(words);
  });

  it("says nothing of a send-back once the step has run again", async () => {
    const runs = [
      run("r1", "review", { role_id: "code_reviewer", outcome: "steer", started_at: at(1) }),
      run("r2", "develop", { started_at: at(2) }),
    ];
    expect((await render({ runs }, "running"))[1].textContent).toBe("Waiting here");
  });

  it("counts a gate's pause and its decision as one attempt", async () => {
    const gate = { role_id: "_builtin:human_gate", agent_backend: "builtin" };
    const runs = [
      run("r1", "merge_approval", { ...gate, outcome: "paused", started_at: at(1) }),
      run("r2", "merge_approval", { ...gate, outcome: "approve", started_at: at(2) }),
    ];
    await render({ status: "done", workflow_current_step: "done", runs }, "not_running", null);
    const table = await screen.findByRole("table", { name: "Steps" });
    expect(within(table).getByText("Merge approval").closest("tr")).toHaveTextContent("Approved");
    expect(within(table).getAllByText("Merge approval")).toHaveLength(1);
  });

  it("gives each attempt of a step a row, in the order they ran, with its own time and cost", async () => {
    const runs = [
      run("r1", "develop", { started_at: at(1), cost_usd: 0.5 }),
      run("r2", "test", { outcome: "fail", started_at: at(2), cost_usd: 0 }),
      run("r3", "develop", { started_at: at(3), cost_usd: 0.25 }),
    ];
    await render({ status: "in_progress", workflow_current_step: "test", runs }, "running");
    const table = await screen.findByRole("table", { name: "Steps" });
    const rows = within(table).getAllByRole("row").slice(1);
    const cells = rows.map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent));
    expect(cells.map(([step]) => step)).toEqual(["Develop", "Test", "Develop", "Test", "Review", "Merge approval", "Merge"]);
    expect(cells.map((row) => row[4]).slice(0, 3)).toEqual(["$0.50", "", "$0.25"]);
    expect(cells[1][1]).toMatch(/failed/i);
    expect(cells[3][1]).toBe("Waiting here");
    expect(screen.getByRole("region", { name: /^Steps/ })).toHaveTextContent("4 of 7");
  });

  it("folds the earlier attempts of a long history, and shows them when asked", async () => {
    const runs = Array.from({ length: 20 }, (_, index) =>
      run(`r${index}`, index % 2 ? "test" : "develop", { outcome: index % 2 ? "fail" : "done", started_at: `2026-11-11T10:${10 + index}:00Z` }),
    );
    await render({ runs }, "running");
    const table = await screen.findByRole("table", { name: "Steps" });
    // 20 attempts, where it is, and the four steps ahead.
    expect(within(table).getAllByRole("row")).toHaveLength(1 + 12);
    fireEvent.click(screen.getByRole("button", { name: "Show the 13 earlier" }));
    expect(within(table).getAllByRole("row")).toHaveLength(1 + 25);
    fireEvent.click(screen.getByRole("button", { name: "Show only the latest" }));
    expect(within(table).getAllByRole("row")).toHaveLength(1 + 12);
  });
});

describe("the step that runs", () => {
  const RUNNING = { role: "developer", started_at: "2026-11-11T10:00:00Z", worker: "bench", worker_seen_at: null, queued: null, last: null, said: null };
  const running = (fields = {}, more = {}) =>
    taskDetail({
      status: "in_progress", workflow_current_step: "develop", awaiting_human_gate: false, blocked_kind: null, step_running: true,
      running: { ...RUNNING, ...fields }, ...more,
    });
  /** The row of the step that runs: the only one with a line under it. */
  const stepRow = async () => {
    const table = await screen.findByRole("table", { name: "Steps" });
    await waitFor(() => expect(table.querySelectorAll(".table__below")).toHaveLength(1));
    return table.querySelector(".table__below").closest("tr");
  };

  it("says on its own row the last thing its agent said, and the file it wrote", async () => {
    const said = { text: "The report has the **duration** now.\n\nI go on with the result line.", at: "2026-11-11T10:05:00Z" };
    await renderTask(BASE, taskRoutes({ task: running({ said, last: { path: "src/report.py" } }) }));
    const row = await stepRow();
    expect(within(row).getAllByRole("cell")[0]).toHaveTextContent("Develop");
    expect(row).toHaveTextContent("Running");
    expect(row).toHaveTextContent("The report has the duration now.");
    expect(row).toHaveTextContent("I go on with the result line.");
    expect(row).toHaveTextContent("Editing src/report.py.");
  });

  it("changes what it says without a reload when its agent says something", async () => {
    await renderTask(BASE, taskRoutes({ task: running({ said: { text: "Reading the runner.", at: "2026-11-11T10:05:00Z" } }) }));
    const row = await stepRow();
    expect(row).toHaveTextContent("Reading the runner.");
    act(() =>
      publishProjectEvent({ event_type: "agent.message", task_id: TASK_ID, timestamp: "2026-11-11T10:06:00Z", payload: { text: "Writing the test." } }),
    );
    expect(row).toHaveTextContent("Writing the test.");
    expect(row).not.toHaveTextContent("Reading the runner.");
  });

  it("says what the step does while nothing was said, and what a step without an agent does", async () => {
    await renderTask(BASE, taskRoutes({ task: running() }));
    expect(await stepRow()).toHaveTextContent("The developer has not said anything yet.");
    cleanup();
    await renderTask(BASE, taskRoutes({ task: running({ role: "_builtin:run_tests" }, { workflow_current_step: "test" }) }));
    expect(await stepRow()).toHaveTextContent("Running the project's tests.");
  });

  it("says that a step no worker has taken waits for one, in the row and in the facts", async () => {
    const queued = { worker: "bench", since: "2026-11-11T10:00:00Z" };
    await renderTask(BASE, taskRoutes({ task: running({ queued }) }));
    const row = await stepRow();
    expect(row).toHaveTextContent("Waiting");
    expect(row).toHaveTextContent("For bench to take it");
    const facts = screen.getByRole("region", { name: "Task" });
    expect(within(facts).getByText("Step sent")).toBeInTheDocument();
    expect(within(facts).queryByText("Works on")).toBeNull();
  });

  it("has where it runs and since when among the task's facts, and no Now", async () => {
    await renderTask(BASE, taskRoutes({ task: running() }));
    const facts = await screen.findByRole("region", { name: "Task" });
    expect(facts).toHaveTextContent(/Status\s*Running\s*Develop/);
    expect(facts).toHaveTextContent(/Works on\s*bench/);
    expect(facts).toHaveTextContent(/Step started\s*11 Nov/);
    expect(screen.queryByRole("region", { name: "Now" })).toBeNull();
  });

  it("is not there when no step runs", async () => {
    await renderTask();
    const table = await screen.findByRole("table", { name: "Steps" });
    expect(table.querySelector(".table__below")).toBeNull();
    const facts = screen.getByRole("region", { name: "Task" });
    for (const term of ["Works on", "Step started", "Step sent"]) expect(within(facts).queryByText(term)).toBeNull();
  });
});

describe("what waits for a task", () => {
  it("lists what needs it in Details, as Depends on lists what it needs", async () => {
    const task = taskDetail({
      needed_by: [{ id: "t-later", task_key: "FOR-20", title: "Use the new report", status: "todo" }],
    });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await screen.findByRole("region", { name: "Task" });
    expect(within(details).getByText("Needed by")).toBeInTheDocument();
    expect(within(details).getByRole("link", { name: "FOR-20 Use the new report" })).toHaveAttribute("href", "/dashboard/tasks/t-later");
  });
});

describe("a task closed by hand", () => {
  it("says so in Details, with the reason", async () => {
    const task = taskDetail({
      status: "done",
      finished: { how: "closed_by_hand", reason: "Done elsewhere.", by: "alice", at: "2026-11-13T09:00:00Z", sha: null },
    });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await screen.findByRole("region", { name: "Task" });
    expect(details).toHaveTextContent(/Marked done\s*By hand by alice on 13 Nov, not checked by Foreman\. Done elsewhere\./);
    expect(details).toHaveTextContent(/Status\s*Done, closed by hand/);
  });

  it("says a task moved past its merge was not merged, with who and why", async () => {
    const task = taskDetail({
      status: "done",
      finished: { how: "merge_passed_over", reason: "Shipped by the release team.", by: "alice", at: "2026-11-13T09:00:00Z", sha: COMMIT },
    });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await screen.findByRole("region", { name: "Task" });
    expect(details).toHaveTextContent(/Not merged\s*Its merge passed over by alice on 13 Nov; not merged\. Shipped by the release team\./);
    expect(details).toHaveTextContent(/Status\s*Done, merge passed over/);
  });

  it("says nothing for a task the engine finished", async () => {
    const finished = { how: "merged", by: null, at: "2026-11-13T09:00:00Z", sha: COMMIT, reason: null };
    await renderTask(BASE, taskRoutes({ task: taskDetail({ status: "done", finished }) }));
    const details = await screen.findByRole("region", { name: "Task" });
    expect(details).not.toHaveTextContent("Marked done");
    expect(details).toHaveTextContent(/Status\s*Done\s*Key/);
  });
});

describe("a task merged by hand", () => {
  // FOR-178, 2026-12-03: Foreman's review failed, a person reviewed it, merged
  // it into main by hand as b8c0097 and recorded that with `foreman task done
  // --merged`. The merge and the approval are the person's; the review keeps
  // its own result.
  const MERGED = "b8c00978e2f86dec3013781017a508e1f0b907d4";
  const HEAD = "522fb58" + "0".repeat(33);
  const REASON = "Merged by hand after an independent review found it ready.";

  function handMerged() {
    const late = (minute) => on("11-12").replace(":00:00Z", `:${String(minute).padStart(2, "0")}:00Z`);
    return taskDetail({
      status: "done",
      workflow_current_step: null,
      awaiting_human_gate: false,
      gate_policy: null,
      blocked_kind: null,
      blocked_reason: null,
      runs: [
        run("r1", "develop", { outcome: "done", duration_ms: 64000, started_at: late(1), commit_sha: HEAD }),
        // The engine's record of the route it took after Develop: not Develop's result.
        run("r2", "develop", {
          role_id: "_builtin:orchestrator",
          agent_backend: "orchestrator",
          outcome: "success",
          outcome_detail: "No route's facts held: the default, to test",
          duration_ms: null,
          model: null,
          started_at: late(2),
        }),
        run("r3", "test", { outcome: "success", duration_ms: 114200, started_at: late(3) }),
        run("r4", "review", {
          role_id: "code_reviewer",
          outcome: "error",
          outcome_detail: "The reviewer approved a change it had not read.",
          started_at: late(4),
        }),
        run("r5", "merge_approval", {
          role_id: "_builtin:human_gate",
          agent_backend: "human",
          outcome: "approve",
          outcome_detail: REASON,
          duration_ms: null,
          model: null,
          commit_sha: HEAD,
          actor: "masis",
          started_at: late(30),
        }),
        run("r6", "merge", {
          role_id: "_builtin:merge",
          agent_backend: "human",
          outcome: "success",
          outcome_detail: "Merged by hand into main as b8c0097 by masis.",
          duration_ms: null,
          model: null,
          actor: "masis",
          record: { kind: "hand_merge", fields: { merged_by: "masis", sha: MERGED, branch_head: HEAD, target: "main" } },
          started_at: late(30),
        }),
      ],
      finished: { how: "merged_by_hand", by: "masis", at: late(30), sha: MERGED, reason: REASON },
    });
  }

  it("shows the merge and its approval done by the person, and the review as it ended", async () => {
    await renderTask(BASE, taskRoutes({ task: handMerged() }));
    const table = await screen.findByRole("table", { name: "Steps" });
    const rows = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent));
    expect(rows).toEqual([
      ["Develop", "Committed 522fb58", "Developer", "1 min 4 s", "$0.10"],
      ["Test", "Passed", "Foreman", "1 min 54 s", "$0.10"],
      ["Review", "Failed", "Code reviewer", "7 s", "$0.10"],
      ["Merge approval", "Approved", "masis", "", "$0.10"],
      ["Merge", "Merged by hand as b8c0097", "masis", "", "$0.10"],
    ]);
    expect(within(table).queryByText("a user")).toBeNull();
    expect(within(table).queryByText("Took a route")).toBeNull();
  });

  it("says who merged it and how in Details", async () => {
    await renderTask(BASE, taskRoutes({ task: handMerged() }));
    const details = await screen.findByRole("region", { name: "Task" });
    expect(details).toHaveTextContent(/Status\s*Done, merged by hand/);
    expect(details).toHaveTextContent(`MergedBy hand by masis on 12 Nov as b8c0097. ${REASON}`);
  });
});

describe("the task's actions beside its title", () => {
  function openMore() {
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    return screen.getByRole("menu", { name: "Task actions" });
  }

  /** The names of the buttons beside the title, in order, with the menu closed (More is an icon with a name). */
  const inPlainSight = () =>
    [...document.querySelector(".title-row__actions").querySelectorAll("button")].map(
      (button) => button.getAttribute("aria-label") ?? button.textContent,
    );

  /** Press an action where it is: a button beside the title, else an item of More. */
  function choose(label) {
    const button = within(document.querySelector(".title-row__actions")).queryByRole("button", { name: label });
    if (button) fireEvent.click(button);
    else fireEvent.click(within(openMore()).getByRole("menuitem", { name: label }));
  }

  const AT = "2026-11-02T14:02:00Z";
  const PAUSED = { scope: "task", kind: "pause", mode: "finish_step", by: "ana", at: AT };
  const STOPPED = { ...PAUSED, mode: "now" };
  const SPRINT_BLOCK = { scope: "sprint", kind: "block", mode: "finish_step", by: "ana", at: AT, reason: "design review" };
  const BLOCKING = { scope: "task", kind: "blocking", mode: "finish_step", by: "ana", at: AT, reason: "wrong approach" };
  const RUNNING = { status: "in_progress", workflow_current_step: "develop", step_running: true };

  // What depends on the task's state and its holds (ADR-0043), and closing
  // it, are buttons; More holds what is rare. While a step of it runs the
  // task can be neither closed nor deleted: the API refuses both.
  it.each([
    ["running", RUNNING, ["Pause", "Stop"], ["Block"]],
    ["pausing", { ...RUNNING, hold: PAUSED }, ["Resume", "Stop"], ["Block"]],
    ["stopping", { ...RUNNING, hold: STOPPED }, ["Resume"], ["Block"]],
    ["being blocked", { ...RUNNING, hold: BLOCKING }, ["Unblock", "Stop"], []],
    ["left part-way", { status: "in_progress", workflow_current_step: "merge" }, ["Run next", "Pause", "Close"], ["Block", "Delete"]],
    ["paused", { status: "in_progress", workflow_current_step: "merge", hold: PAUSED }, ["Resume", "Close"], ["Block", "Delete"]],
    ["queued", { status: "todo" }, ["Run next", "Pause", "Close"], ["Block", "Split into smaller tasks", "Delete"]],
    ["waiting for an unfinished task", { status: "todo", dependencies: [{ id: "t-1", task_key: "FOR-1", title: "First", status: "todo" }] }, ["Pause", "Close"], ["Block", "Split into smaller tasks", "Delete"]],
    ["waiting for a done task", { status: "todo", dependencies: [{ id: "t-1", task_key: "FOR-1", title: "First", status: "done" }] }, ["Run next", "Pause", "Close"], ["Block", "Split into smaller tasks", "Delete"]],
    ["held by its sprint's block", { status: "todo", hold: SPRINT_BLOCK }, ["Sprint blocked", "Close"], ["Split into smaller tasks", "Delete"]],
    ["blocked by the engine", { status: "blocked", blocked_kind: "engine", awaiting_human_gate: false }, ["Close"], ["Delete"]],
    ["at a gate", {}, ["Pause", "Close"], ["Delete"]],
    ["in the backlog", { status: "todo", in_backlog: true }, [], ["Split into smaller tasks", "Decline", "Delete"]],
    ["done", { status: "done" }, ["Reopen"], ["Delete"]],
    ["cancelled", { status: "cancelled" }, ["Reopen"], ["Delete"]],
  ])("shows what exists for a task that is %s", async (_, fields, buttons, more) => {
    await renderTask(BASE, taskRoutes({ task: taskDetail(fields) }));
    await waitFor(() => expect(inPlainSight()).toEqual([...buttons, "Edit", ...(more.length ? ["More"] : [])]));
    if (more.length) expect(within(openMore()).getAllByRole("menuitem").map((item) => item.textContent)).toEqual(more);
  });

  it("says why Resume would do nothing under a block above, and Stop is the red one", () => {
    expect(actionsFor({ status: "todo", in_backlog: false, hold: SPRINT_BLOCK }).heldAbove).toEqual(SPRINT_BLOCK);
    expect(TASK_ACTIONS.stop.variant).toBe("danger");
  });

  it.each([
    ["Pause", "pause", { status: "todo" }, "Paused FOR-14."],
    ["Stop", "stop", RUNNING, "Stopped FOR-14. The step runs again on Resume."],
    ["Resume", "resume", { status: "in_progress", workflow_current_step: "merge", hold: PAUSED }, "Resumed FOR-14."],
  ])("%s acts at once, with no question, and a refusal shows beside the title", async (label, action, fields, done) => {
    const routes = taskRoutes({ task: taskDetail(fields) });
    let refuse = true;
    routes[post(action)] = () => (refuse ? reply(400, { error: `Cannot ${action} this task`, code: "invalid_request" }) : { ok: true });
    const { fetchImpl } = await renderTask(BASE, routes);
    fireEvent.click(await screen.findByRole("button", { name: label }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByRole("alert")).toHaveTextContent(`Cannot ${action} this task.`);
    refuse = false;
    fireEvent.click(screen.getByRole("button", { name: label }));
    expect(await screen.findByText(done)).toBeInTheDocument();
    expect(postCalls(fetchImpl, action)).toHaveLength(2);
  });

  it("answers a blocked task's question in its decision only, not in More as well", async () => {
    await renderTask(BASE, taskRoutes({ task: taskDetail({ status: "blocked", blocked_kind: "engine", awaiting_human_gate: false }) }));
    expect(within(decision()).getByRole("button", { name: "Unblock" })).toBeInTheDocument();
    expect(within(openMore()).queryByRole("menuitem", { name: "Unblock" })).toBeNull();
  });

  it.each([
    ["Block", "block", { status: "todo" }, "Why it is blocked", { reason: "Waiting for a key." }, "Blocked FOR-14."],
    ["Reopen", "reopen", { status: "done" }, null, {}, "Reopened FOR-14. It is back in the queue."],
    ["Decline", "decline", { status: "todo", in_backlog: true }, "Why it is declined (optional)", { reason: "Waiting for a key." }, "Declined FOR-14."],
  ])("%s is confirmed, calls its endpoint, and shows a refusal", async (label, action, fields, ask, body, done) => {
    const routes = taskRoutes({ task: taskDetail(fields) });
    let refuse = true;
    routes[post(action)] = () => (refuse ? reply(400, { error: `Cannot ${action} this task`, code: "invalid_request" }) : { ok: true });
    const { fetchImpl } = await renderTask(BASE, routes);
    choose(label);
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAccessibleDescription(/./);
    expect(postCalls(fetchImpl, action)).toHaveLength(0);
    if (ask) fireEvent.change(within(dialog).getByLabelText(ask), { target: { value: "Waiting for a key." } });
    const confirm = within(dialog).getByRole("button", { name: new RegExp(`^${label}( task)?$`) });
    fireEvent.click(confirm);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(`Cannot ${action} this task.`);
    refuse = false;
    fireEvent.click(confirm);
    expect(await screen.findByText(done)).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    const sent = postCalls(fetchImpl, action);
    expect(sent).toHaveLength(2);
    expect(sent[1].body).toEqual(body);
  });

  it("Run next puts this task first in line, at once", async () => {
    const routes = taskRoutes({ task: taskDetail({ status: "todo" }) });
    const url = "POST /api/v1/projects/foreman/agent/start";
    routes[url] = { started: true };
    const { fetchImpl } = await renderTask(BASE, routes);
    choose("Run next");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(await screen.findByText("FOR-14 runs next.")).toBeInTheDocument();
    expect(fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === url)[0].body).toEqual({ task_id: TASK_ID });
  });

  describe("Close", () => {
    async function openClose(routes = taskRoutes({ task: taskDetail({ status: "todo" }) })) {
      const rendered = await renderTask(BASE, routes);
      choose("Close");
      return { ...rendered, dialog: screen.getByRole("dialog", { name: "Close this task" }) };
    }

    it("asks how the task ends, and calls nothing until that is said", async () => {
      const { fetchImpl, dialog } = await openClose();
      expect(within(dialog).getByRole("radio", { name: /^Not needed.*Its worktree is removed/ })).toBeInTheDocument();
      expect(within(dialog).getByRole("radio", { name: /^Already done.*Foreman tests, reviews and merges nothing/ })).toBeInTheDocument();
      expect(within(dialog).getAllByRole("radio").map((radio) => radio.checked)).toEqual([false, false]);
      expect(within(dialog).queryByLabelText("Why it is done")).toBeNull();
      fireEvent.click(within(dialog).getByRole("button", { name: "Close task" }));
      expect(within(dialog).getByRole("alert")).toHaveTextContent("Say how it ends.");
      expect(postCalls(fetchImpl, "cancel")).toHaveLength(0);
      expect(postCalls(fetchImpl, "complete")).toHaveLength(0);
    });

    it("as not needed, cancels the task, and shows a refusal", async () => {
      const routes = taskRoutes({ task: taskDetail({ status: "todo" }) });
      let refuse = true;
      routes[post("cancel")] = () => (refuse ? reply(400, { error: "Cannot cancel this task", code: "invalid_request" }) : { ok: true });
      const { fetchImpl, dialog } = await openClose(routes);
      fireEvent.click(within(dialog).getByRole("radio", { name: /^Not needed/ }));
      expect(within(dialog).queryByLabelText("Why it is done")).toBeNull();
      const confirm = within(dialog).getByRole("button", { name: "Cancel task" });
      fireEvent.click(confirm);
      expect(await within(dialog).findByRole("alert")).toHaveTextContent("Cannot cancel this task.");
      refuse = false;
      fireEvent.click(confirm);
      expect(await screen.findByText("Cancelled FOR-14.")).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(postCalls(fetchImpl, "cancel")).toHaveLength(2);
      expect(postCalls(fetchImpl, "complete")).toHaveLength(0);
    });

    it("as already done, needs the reason, then marks the task done with it", async () => {
      const routes = taskRoutes({ task: taskDetail({ status: "blocked", blocked_kind: "engine", awaiting_human_gate: false }) });
      routes[post("complete")] = { ok: true };
      const { fetchImpl, dialog } = await openClose(routes);
      fireEvent.click(within(dialog).getByRole("radio", { name: /^Already done/ }));
      const confirm = within(dialog).getByRole("button", { name: "Mark done" });
      fireEvent.click(confirm);
      expect(within(dialog).getByText("A reason is needed.")).toBeInTheDocument();
      expect(postCalls(fetchImpl, "complete")).toHaveLength(0);
      fireEvent.change(within(dialog).getByLabelText("Why it is done"), { target: { value: " Merged by hand in 721d877. " } });
      fireEvent.click(confirm);
      expect(await screen.findByText("Marked FOR-14 done.")).toBeInTheDocument();
      expect(postCalls(fetchImpl, "complete")[0].body).toEqual({ reason: "Merged by hand in 721d877." });
      expect(postCalls(fetchImpl, "cancel")).toHaveLength(0);
    });
  });

  it("Block needs a reason before it calls anything", async () => {
    const { fetchImpl } = await renderTask(BASE, taskRoutes({ task: taskDetail({ status: "todo" }) }));
    fireEvent.click(within(openMore()).getByRole("menuitem", { name: "Block" }));
    const dialog = screen.getByRole("dialog", { name: "Block this task" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Block task" }));
    expect(within(dialog).getByText("A reason is needed.")).toBeInTheDocument();
    expect(postCalls(fetchImpl, "block")).toHaveLength(0);
  });

  it("Delete is confirmed, shows a refusal, then goes to the sprint", async () => {
    const routes = taskRoutes({ task: taskDetail({ status: "todo" }) });
    const url = `DELETE /api/v1/tasks/${TASK_ID}`;
    let refuse = true;
    routes[url] = () => (refuse ? reply(400, { error: "A running agent step protects this task", code: "invalid_request" }) : { ok: "deleted" });
    const { fetchImpl } = await renderTask(BASE, routes);
    fireEvent.click(within(openMore()).getByRole("menuitem", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete this task" });
    expect(dialog).toHaveTextContent("This cannot be undone.");
    expect(within(dialog).getByRole("button", { name: "Keep it as it is" })).toHaveFocus();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete task" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("A running agent step protects this task.");
    refuse = false;
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete task" }));
    await waitFor(() => expect(window.location.pathname).toBe("/dashboard/sprints/sprint-56"));
    expect(fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === url)).toHaveLength(2);
  });
});

describe("the documents a task rests on", () => {
  const RESTS_ON = [
    { path: "docs/adr/ADR-0041.md", heading: "6", commit: "a4c45fa" + "0".repeat(33) },
    { path: "docs/specs/engine-design-v3.md", heading: "", commit: "e1bfd96" + "0".repeat(33) },
  ];

  it("lists each with the commit it was named at, and says nothing when there are none", async () => {
    const { unmount } = await renderTask(BASE, taskRoutes({ task: taskDetail({ rests_on: RESTS_ON }) }));
    const section = (await screen.findByRole("heading", { name: "Rests on" })).closest("section");
    const items = within(section).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "docs/adr/ADR-0041.md 6Named at a4c45fa",
      "docs/specs/engine-design-v3.md Named at e1bfd96",
    ]);
    unmount();
    await renderTask();
    expect(screen.queryByRole("heading", { name: "Rests on" })).toBeNull();
  });

  it("shows each criterion's check inline in the criteria list, says who wrote it, and lists the expected files", async () => {
    const plan = {
      run_id: "run-plan",
      step: "plan",
      completed_at: "2026-11-28T10:00:00Z",
      summary: "Two checks.",
      criteria: [
        { criterion: "Duration is reported", check: "test", how: "tests/test_report.py::test_duration", added: false, origin: "filed" },
        { criterion: "The wording is plain", check: "judgement", how: "Plainness is a reading, not a test.", added: true, origin: "planner" },
      ],
      expected_files: [{ path: "foreman/report.py", why: "It builds the result line." }],
    };
    const acceptance_criteria = "- Duration is reported\n- The wording is plain";
    const { unmount } = await renderTask(BASE, taskRoutes({ task: taskDetail({ plan, acceptance_criteria }) }));
    const section = await screen.findByRole("region", { name: /^Files the plan expects/ });
    const checks = screen.getByRole("list", { name: "Criteria" });
    expect(within(checks).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Duration is reported (filed)Test: tests/test_report.py::test_duration",
      "The wording is plain (planner)Reviewer's judgement: Plainness is a reading, not a test.",
    ]);
    expect(within(section).getByRole("list", { name: "Expected files" })).toHaveTextContent("foreman/report.py It builds the result line.");
    unmount();
    // Criteria a person changed since the plan are the task's own: each is shown, and the one with no check shows none.
    const edited = await renderTask(BASE, taskRoutes({ task: taskDetail({ plan, acceptance_criteria: "- Something else entirely\n- Duration is reported." }) }));
    await screen.findByText("Something else entirely");
    const after = screen.getByRole("list", { name: "Criteria" });
    expect(within(after).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Something else entirely",
      "Duration is reported. (filed)Test: tests/test_report.py::test_duration",
    ]);
    edited.unmount();
    await renderTask();
    expect(screen.queryByRole("region", { name: /^Files the plan expects/ })).toBeNull();
  });

  it("lists the files a step froze inside the criteria area, without a section of its own, and marks one a later step changed", async () => {
    const frozen = {
      files: ["docs/plan.md", "checks/a.sh", "checks/b.sh"],
      commit: "c0ffee1" + "0".repeat(33),
      step: "plan",
      touched: [{ path: "docs/plan.md", step: "develop", commit: "d00d123" + "0".repeat(33) }],
    };
    const { unmount } = await renderTask(BASE, taskRoutes({ task: taskDetail({ frozen }) }));
    const section = (await screen.findByRole("heading", { name: /^Acceptance criteria/ })).closest("section");
    const list = within(section).getByLabelText("Frozen files");
    // What accepting does is said only where there is a change to accept.
    expect(within(list).getByText(/3 files frozen by Plan at/)).toHaveTextContent("c0ffee1. The task does not merge until you accept the change or Plan freezes it again.");
    expect(within(list).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "docs/plan.mdchanged, noticed after DevelopAccept",
      "checks/a.sh",
      "checks/b.sh",
    ]);
    // The path, then what is known on its own line, with the action at its end.
    const changed = within(list).getAllByRole("listitem")[0];
    expect(changed.querySelector(".fact-row__detail")).toHaveTextContent("changed, noticed after Develop");
    expect(changed.querySelector(".fact-row__actions")).toHaveTextContent("Accept");
    expect(screen.queryByRole("heading", { name: "Frozen files" })).toBeNull();
    unmount();
    await renderTask(BASE, taskRoutes({ task: taskDetail({ frozen: { files: [], commit: "", step: "", touched: [] } }) }));
    expect(screen.queryByLabelText("Frozen files")).toBeNull();
  });

  it("accepts a change to frozen files, one or all, and reads the task again", async () => {
    const frozen = {
      files: ["docs/plan.md", "checks/a.sh"],
      commit: "c0ffee1" + "0".repeat(33),
      step: "plan",
      head: "d00d123" + "0".repeat(33),
      touched: [
        { path: "docs/plan.md", step: "develop", commit: "d00d123" + "0".repeat(33) },
        { path: "checks/a.sh", step: "develop", commit: "d00d123" + "0".repeat(33) },
      ],
    };
    const routes = taskRoutes({ task: taskDetail({ frozen }) });
    routes[`POST /api/v1/tasks/${TASK_ID}/accept-frozen`] = taskDetail({ frozen: { ...frozen, touched: [] } });
    const { fetchImpl } = await renderTask(BASE, routes);
    const list = await screen.findByLabelText("Frozen files");
    const before = taskReads(fetchImpl);
    fireEvent.click(within(list).getAllByRole("button", { name: "Accept" })[0]);
    expect(await screen.findByRole("status")).toHaveTextContent("Accepted the change to 1 frozen file.");
    expect(calls(fetchImpl, "POST", `/api/v1/tasks/${TASK_ID}/accept-frozen`)[0].body).toEqual({ paths: ["docs/plan.md"], expected_head: frozen.head });
    await waitFor(() => expect(taskReads(fetchImpl)).toBeGreaterThan(before));
    fireEvent.click(within(list).getByRole("button", { name: "Accept all 2 changes" }));
    await waitFor(() => expect(calls(fetchImpl, "POST", `/api/v1/tasks/${TASK_ID}/accept-frozen`)).toHaveLength(2));
    // "Accept all" names the files it showed, so a file changed since is not accepted unseen.
    expect(calls(fetchImpl, "POST", `/api/v1/tasks/${TASK_ID}/accept-frozen`)[1].body).toEqual({
      paths: ["docs/plan.md", "checks/a.sh"],
      expected_head: frozen.head,
    });
  });

  it("shows the task's labels, and marks one the project no longer names", async () => {
    const { unmount } = await renderTask(
      BASE,
      taskRoutes({ task: taskDetail({ labels: ["ui", "needs-docs"], unknown_labels: ["needs-docs"] }) }),
    );
    expect((await screen.findByText("Labels")).nextElementSibling).toHaveTextContent("ui, needs-docs (unknown)");
    unmount();
    await renderTask(BASE, taskRoutes({ task: taskDetail({ labels: [], unknown_labels: [] }) }));
    await screen.findByRole("region", { name: "Task" });
    expect(screen.queryByText("Labels")).toBeNull();
  });

  it("says a document changed in a merge since it was named, and shows what changed", async () => {
    const changed = { commit: "abc1234" + "0".repeat(33), task_key: "FOR-80", at: "2026-11-27T10:00:00Z" };
    const rests = [{ ...RESTS_ON[0], changed }, { ...RESTS_ON[1], changed: null }];
    const routes = taskRoutes({ task: taskDetail({ rests_on: rests }) });
    routes[`GET /api/v1/tasks/${TASK_ID}/documents/diff?path=${encodeURIComponent("docs/adr/ADR-0041.md")}&heading=6`] = {
      task_id: TASK_ID,
      path: "docs/adr/ADR-0041.md",
      from_commit: RESTS_ON[0].commit,
      to_commit: changed.commit,
      task_key: "FOR-80",
      diff: "@@ -1,2 +1,2 @@\n # ADR-0041\n-The task layer.\n+Superseded.\n",
      truncated: false,
      cap_chars: 200000,
      total_chars: 50,
    };
    await renderTask(BASE, routes);
    const section = (await screen.findByRole("heading", { name: "Rests on" })).closest("section");
    const items = within(section).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Named at a4c45fa, changed in FOR-80's merge (abc1234)");
    expect(items[0].querySelector(".fact-row__actions")).toHaveTextContent(/See what changed\s*Mark as read/);
    expect(items[1]).not.toHaveTextContent("changed in");
    expect(within(section).getAllByRole("button", { name: "See what changed" })).toHaveLength(1);
    fireEvent.click(within(section).getByRole("button", { name: "See what changed" }));
    const dialog = await screen.findByRole("dialog", { name: "docs/adr/ADR-0041.md changed" });
    expect(dialog).toHaveTextContent("From a4c45fa, where this task named it, to abc1234.");
    expect(await within(dialog).findByText("Superseded.")).toBeInTheDocument();
  });

  it("marks a changed document as read at the default branch's commit now, which reloads the task", async () => {
    const changed = { commit: "abc1234" + "0".repeat(33), task_key: "FOR-80", at: "2026-11-27T10:00:00Z", default_commit: "fed9876" + "0".repeat(33) };
    const rests = [{ ...RESTS_ON[0], changed }, { ...RESTS_ON[1], changed: null }];
    const routes = taskRoutes({ task: taskDetail({ rests_on: rests }) });
    const url = `POST /api/v1/tasks/${TASK_ID}/documents/restamp`;
    routes[url] = taskDetail({ rests_on: [{ ...RESTS_ON[0], commit: changed.default_commit, changed: null }, RESTS_ON[1]] });
    const { fetchImpl } = await renderTask(BASE, routes);
    const section = (await screen.findByRole("heading", { name: "Rests on" })).closest("section");
    expect(within(section).getAllByRole("button", { name: "Mark as read" })).toHaveLength(1);
    expect(within(section).getByRole("button", { name: "Mark as read" })).toHaveAttribute("title", "Marks it read at fed9876, the default branch now");
    const before = taskReads(fetchImpl);
    fireEvent.click(within(section).getByRole("button", { name: "Mark as read" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Marked docs/adr/ADR-0041.md as read at fed9876.");
    expect(calls(fetchImpl, "POST", `/api/v1/tasks/${TASK_ID}/documents/restamp`)[0].body).toEqual({ path: "docs/adr/ADR-0041.md", heading: "6" });
    await waitFor(() => expect(taskReads(fetchImpl)).toBeGreaterThan(before));
  });

  it("writes a path with a # in it so that it reads back as the same document", async () => {
    const routes = taskRoutes({ task: taskDetail({ rests_on: [{ path: "docs/a#b.md", heading: "", commit: RESTS_ON[0].commit }, RESTS_ON[0]] }) });
    await renderTask(BASE, routes);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("dialog", { name: "Edit task" });
    expect(within(dialog).getByLabelText("Documents it rests on")).toHaveValue("docs/a#b.md #\ndocs/adr/ADR-0041.md#6");
  });

  it("opens a document as it was at the commit it was named at", async () => {
    const routes = taskRoutes({ task: taskDetail({ rests_on: RESTS_ON }) });
    routes[`GET /api/v1/tasks/${TASK_ID}/documents?path=${encodeURIComponent("docs/adr/ADR-0041.md")}&heading=6`] = {
      task_id: TASK_ID,
      path: "docs/adr/ADR-0041.md",
      heading: "6",
      commit: RESTS_ON[0].commit,
      text: "# ADR-0041\nThe task layer.",
      truncated: false,
      cap_chars: 200000,
      total_chars: 26,
    };
    await renderTask(BASE, routes);
    fireEvent.click(await screen.findByRole("button", { name: "docs/adr/ADR-0041.md 6" }));
    const dialog = await screen.findByRole("dialog", { name: "docs/adr/ADR-0041.md" });
    expect(await within(dialog).findByText(/The task layer\./)).toBeInTheDocument();
    expect(dialog).toHaveTextContent(", as it was at a4c45fa.");
  });

  it("scrolls to and frames the linked section by default while keeping the whole document scrollable", async () => {
    const adr45 = { path: "docs/adr/ADR-0045.md", heading: "4. Repeats and limits", commit: "37917af" + "0".repeat(33) };
    const docText = [
      "# ADR-0045: Findings",
      "",
      "### 3. A finding's state is worked out, never stored twice",
      "",
      "Derived from events.",
      "",
      "### 4. Repeats and limits",
      "",
      "Deduplicated without line numbers.",
      "",
      "### 5. An escape",
      "",
      "One cause per escape.",
    ].join("\n");
    const routes = taskRoutes({ task: taskDetail({ rests_on: [adr45] }) });
    const query = new URLSearchParams({ path: adr45.path, heading: adr45.heading }).toString();
    routes[`GET /api/v1/tasks/${TASK_ID}/documents?${query}`] = {
      task_id: TASK_ID,
      path: adr45.path,
      heading: adr45.heading,
      commit: adr45.commit,
      text: docText,
      truncated: false,
      cap_chars: 200000,
      total_chars: docText.length,
    };

    const originalRect = Element.prototype.getBoundingClientRect;
    const rectSpy = vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function mockRect() {
      if (this.classList?.contains("rests-on__text")) {
        return { top: 100, bottom: 500, left: 0, right: 600, width: 600, height: 400, x: 0, y: 100, toJSON() {} };
      }
      if (this.dataset?.linkedSection === "true") {
        return { top: 420, bottom: 540, left: 0, right: 600, width: 600, height: 120, x: 0, y: 420, toJSON() {} };
      }
      return originalRect.call(this);
    });

    try {
      await renderTask(BASE, routes);
      fireEvent.click(await screen.findByRole("button", { name: "docs/adr/ADR-0045.md 4. Repeats and limits" }));
      const dialog = await screen.findByRole("dialog", { name: "docs/adr/ADR-0045.md" });
      expect(await within(dialog).findByText(/Deduplicated without line numbers\./)).toBeInTheDocument();
      expect(dialog).toHaveTextContent("4. Repeats and limits, as it was at 37917af.");
      const viewer = dialog.querySelector(".rests-on__text");
      expect(viewer).not.toBeNull();
      const linked = viewer.querySelector('[data-linked-section="true"]');
      expect(linked).not.toBeNull();
      expect(linked).toHaveTextContent("### 4. Repeats and limits");
      expect(linked).toHaveTextContent("Deduplicated without line numbers.");
      expect(viewer).toHaveTextContent("### 3. A finding's state is worked out, never stored twice");
      expect(viewer).toHaveTextContent("### 5. An escape");
      expect(viewer.scrollTop).toBe(320);
    } finally {
      rectSpy.mockRestore();
    }
  });

  it("says when a large document is windowed around the linked section and still scrolls to it", async () => {
    const adr45 = { path: "docs/adr/ADR-0045.md", heading: "4. Repeats and limits", commit: "37917af" + "0".repeat(33) };
    const docText = [
      "### 3. Prior Rule",
      "",
      "Before.",
      "",
      "### 4. Repeats and limits",
      "",
      "Deduplicated without line numbers.",
    ].join("\n");
    const routes = taskRoutes({ task: taskDetail({ rests_on: [adr45] }) });
    const query = new URLSearchParams({ path: adr45.path, heading: adr45.heading }).toString();
    routes[`GET /api/v1/tasks/${TASK_ID}/documents?${query}`] = {
      task_id: TASK_ID,
      path: adr45.path,
      heading: adr45.heading,
      commit: adr45.commit,
      text: docText,
      truncated: true,
      cap_chars: 200000,
      total_chars: 500000,
      window_start: 210000,
    };

    await renderTask(BASE, routes);
    fireEvent.click(await screen.findByRole("button", { name: "docs/adr/ADR-0045.md 4. Repeats and limits" }));
    const dialog = await screen.findByRole("dialog", { name: "docs/adr/ADR-0045.md" });
    expect(await within(dialog).findByText(/Deduplicated without line numbers\./)).toBeInTheDocument();
    const expectedEnd = (210000 + docText.length).toLocaleString("en-US");
    expect(within(dialog).getByRole("status")).toHaveTextContent(
      `Showing characters 210,001–${expectedEnd} of 500,000, centered on this section.`,
    );
    expect(dialog.querySelector('[data-linked-section="true"]')).toHaveTextContent("### 4. Repeats and limits");
  });

  it("is edited from the task's dialog, one per line, and a refusal is shown as a sentence", async () => {
    const routes = taskRoutes({ task: taskDetail({ rests_on: RESTS_ON }) });
    routes[`PATCH /api/v1/tasks/${TASK_ID}`] = reply(422, {
      error: "docs/nope.md does not exist on main (at a4c45fa0); name a file that is committed there.",
      code: "invalid_request",
    });
    const { fetchImpl } = await renderTask(BASE, routes);
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("dialog", { name: "Edit task" });
    const field = within(dialog).getByLabelText("Documents it rests on");
    expect(field).toHaveValue("docs/adr/ADR-0041.md#6\ndocs/specs/engine-design-v3.md");
    fireEvent.change(field, { target: { value: "docs/nope.md" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("docs/nope.md does not exist on main");
    expect(calls(fetchImpl, "PATCH", `/api/v1/tasks/${TASK_ID}`)[0].body.rests_on).toEqual(["docs/nope.md"]);
  });
});

describe("Overview", () => {
  it("shows the steps with result, by, time and spend", async () => {
    await renderTask();
    const table = await screen.findByRole("table", { name: "Steps" });
    const rows = within(table)
      .getAllByRole("row")
      .slice(1)
      .map((row) => within(row).getAllByRole("cell").map((cell) => cell.textContent));
    expect(rows).toEqual([
      ["Develop", "Committed b232eb1", "Developer", "1 min 4 s", "$0.10"],
      ["Test", "Passed", "Foreman", "1 min 54 s", "$0.10"],
      ["Review", "Approved", "Code reviewer", "7 s", "$0.10"],
      ["Merge approval", "Waiting for you", "A user", "", ""],
      ["Merge", "", "Foreman", "", ""],
    ]);
    // A commit is in the mono face (FOR-F422); a finished result is plain text, and only what waits has a colour.
    expect(within(table).getByText("b232eb1")).toHaveClass("mono");
    expect(within(table).getByText("Passed").className).not.toMatch(/status/);
    expect(within(table).getByText("Waiting for you")).toHaveClass("status");
    // By names the role; the model is on hover.
    expect(within(table).getByText("Developer")).toHaveAttribute("title", "sonnet-5-5");
    // No note pointing at the Activity tab, which is beside Overview already.
    expect(screen.queryByText(/is under/)).toBeNull();
  });

  it("says how many tests the test step ran, as its Activity row does", async () => {
    const task = taskDetail();
    task.runs = task.runs.map((entry) =>
      entry.workflow_step === "test" ? { ...entry, tests: { tests: 1221, passed: 1221, failed: 0, skipped: 0, failed_tests: [] } } : entry,
    );
    await renderTask(BASE, taskRoutes({ task }));
    const table = await screen.findByRole("table", { name: "Steps" });
    const row = within(table).getByText("Test").closest("tr");
    expect(within(row).getAllByRole("cell")[1].textContent).toBe("1,221 passed");
  });

  it("says a review approved, not committed, when the branch was brought up to date before it", async () => {
    // FOR-52, 2026-11-24: the merge step merged main into the branch, so the
    // next review recorded a new head; reviews do not commit.
    const task = taskDetail();
    task.runs = task.runs.map((entry) =>
      entry.workflow_step === "review" ? { ...entry, commit_sha: "299cc5e" + "0".repeat(33) } : entry,
    );
    await renderTask(BASE, taskRoutes({ task }));
    const table = await screen.findByRole("table", { name: "Steps" });
    const row = within(table).getByText("Review").closest("tr");
    expect(within(row).getAllByRole("cell")[1].textContent).toBe("Approved");
  });

  it("has no checks summary: the Steps table and the Checks tab say it", async () => {
    await renderTask();
    await screen.findByRole("table", { name: "Steps" });
    expect(screen.queryByRole("heading", { name: "Checks" })).toBeNull();
    expect(screen.queryByText(/evidence files/i)).toBeNull();
  });

  it("shows the details and the task as filed", async () => {
    await renderTask();
    const details = await detailsColumn();
    await waitFor(() => expect(details).toHaveTextContent(/Workflow\s*development/));
    expect(details).toHaveTextContent(/Status\s*Waiting for merge approval/);
    expect(within(details).getByRole("link", { name: "Sprint 56: engine truthfulness" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    expect(details).toHaveTextContent("A user approves merges (project setting)");
    expect(details).not.toHaveTextContent("plans");
    expect(details).toHaveTextContent(/Type\s*Fix/);
    expect(details).toHaveTextContent(/Branch\s*foreman\/for-14 at b232eb1/);
    await waitFor(() => expect(details).toHaveTextContent(/Changed\s*\+118 −7 in 3 files/));
    // Spend is money; how many steps there were is on Activity.
    expect(details).toHaveTextContent(/Spend\s*\$0\.72/);
    expect(within(details).getByText("$0.72")).toHaveClass("figures");
    expect(details).toHaveTextContent(/Filed by\s*a user on 10 Nov/);
    // What was filed is prose for the wide column, not a fact beside it.
    expect(details).not.toHaveTextContent("It should say how long");
    expect(screen.getByRole("region", { name: "Description" })).toHaveTextContent("It should say how long and what the runner printed.");
    expect(screen.getByRole("region", { name: /^Acceptance criteria/ })).toHaveTextContent("The result line is reported");
    const beside = screen.getByRole("complementary", { name: "Details and overrides" });
    expect(beside).toContainElement(screen.getByRole("region", { name: "Task" }));
    expect(beside).toContainElement(screen.getByRole("heading", { name: "Overrides for this task" }));
  });

  it("has no box for telling the agent something (that is in the side bar) and no overrides on a finished task", async () => {
    await renderTask(BASE, taskRoutes({ task: taskDetail({ status: "done", blocked_kind: null }) }));
    await screen.findByRole("region", { name: "Description" });
    expect(screen.queryByRole("form", { name: "Tell the agent" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Overrides for this task" })).toBeNull();
  });

  it("has no box for telling the agent something on a task that is not finished either", async () => {
    await renderTask(BASE);
    await screen.findByRole("region", { name: "Description" });
    expect(screen.queryByRole("form", { name: "Tell the agent" })).toBeNull();
    expect(screen.queryByText("Guidance for the next agent step")).toBeNull();
  });


  it("refreshes from the project's stream while a step runs", async () => {
    const { fetchImpl } = await renderTask(BASE, taskRoutes({ task: taskDetail({ status: "in_progress", workflow_current_step: "develop", awaiting_human_gate: false, gate_policy: null, blocked_kind: null }) }));
    const source = fetchImpl.EventSource.sources.find((entry) => entry.url === "/api/v1/projects/foreman/stream");
    expect(source).toBeDefined();
    // The project's stream is the only one the page holds open.
    expect(fetchImpl.EventSource.sources.map((entry) => entry.url)).toEqual(["/api/v1/projects/foreman/stream"]);
    const before = taskReads(fetchImpl);
    source.emit({ type: "event", event: { id: "e9", task_id: "another-task" } });
    source.emit({ type: "event", event: { id: "e10", task_id: TASK_ID } });
    source.emit({ type: "event", event: { id: "e11", task_id: TASK_ID } });
    await waitFor(() => expect(taskReads(fetchImpl)).toBe(before + 1));
  });

  it("follows only the project's stream when nothing runs", async () => {
    const { fetchImpl } = await renderTask();
    await waitFor(() => expect(fetchImpl.EventSource.sources.length).toBeGreaterThan(0));
    expect(fetchImpl.EventSource.sources.map((entry) => entry.url)).toEqual(["/api/v1/projects/foreman/stream"]);
  });
});

describe("a task an agent filed", () => {
  const filed = (from) =>
    taskRoutes({
      task: taskDetail({ created_by: "agent:developer", filed_from: from }),
    });

  it("names the task it came from, linked to that task's run", async () => {
    await renderTask(BASE, filed({ task_id: "task-12", task_key: "FOR-12", title: "Parent", run_id: "run-9", exists: true }));
    const details = await screen.findByRole("region", { name: "Task" });
    await waitFor(() => expect(details).toHaveTextContent(/Filed by\s*the developer while working on FOR-12 on 10 Nov/));
    expect(within(details).getByRole("link", { name: "FOR-12" })).toHaveAttribute(
      "href",
      "/dashboard/tasks/task-12/activity?run=run-9",
    );
  });

  it("says so when that task no longer exists", async () => {
    await renderTask(BASE, filed({ task_id: "gone", task_key: null, title: null, run_id: "run-9", exists: false }));
    const details = await screen.findByRole("region", { name: "Task" });
    await waitFor(() =>
      expect(details).toHaveTextContent(/Filed by\s*the developer while working on a task that no longer exists/),
    );
    expect(within(details).queryByRole("link", { name: /gone/ })).toBeNull();
  });
});

describe("a merged task", () => {
  it("says it is merged and as which commit, not how far the default branch has moved", async () => {
    const checks = checksPayload();
    checks.facts.branch = { name: "foreman/for-14", default_branch: "main", ahead: null, behind: null, state: "merged", merged_as: COMMIT };
    await renderTask(`${BASE}/checks`, taskRoutes({ task: taskDetail({ status: "done", blocked_kind: null }), checks }));
    const facts = (await screen.findByRole("heading", { name: "Measured by Foreman" })).closest("section");
    expect(facts).toHaveTextContent("Merged into main");
    expect(facts).toHaveTextContent(COMMIT.slice(0, 7));
    expect(facts).not.toHaveTextContent("behind");
  });

  it("heads its changes with the commit it landed as", async () => {
    const changes = changesPayload({ merged_as: COMMIT, head: { branch: "foreman/for-14", sha: COMMIT } });
    await renderTask(`${BASE}/changes`, taskRoutes({ task: taskDetail({ status: "done", blocked_kind: null }), changes }));
    expect(await screen.findByRole("region", { name: /^Files/ })).toHaveTextContent(/Files\s*3\s*Merged into main as b232eb1/);
  });
});

describe("Overrides for this task", () => {
  const PATCH = `/api/v1/tasks/${TASK_ID}`;

  async function overrides(task = taskDetail(), routes = taskRoutes({ task })) {
    routes[`PATCH ${PATCH}`] = routes[`PATCH ${PATCH}`] ?? { ok: true };
    const utils = await renderTask(BASE, routes);
    const section = (await screen.findByRole("heading", { name: "Overrides for this task" })).closest("section");
    await within(section).findByLabelText("Who decides merge approval");
    return { ...utils, section };
  }

  it("offers who decides for the workflow's gates and a model for each agent step", async () => {
    const { section } = await overrides();
    expect(within(section).queryByLabelText(/plan approval/i)).toBeNull();
    expect(within(section).getByLabelText("Who decides merge approval")).toHaveValue("");
    // A model is chosen from the ones the project has configured, not typed.
    const develop = within(section).getByLabelText("Model for develop");
    expect(develop.tagName).toBe("SELECT");
    expect(develop).toHaveValue("");
    await within(develop).findByRole("option", { name: "claude-opus-5-5" });
    expect(within(develop).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "No override",
      "claude-sonnet-5-5",
      "claude-opus-5-5",
    ]);
    expect(within(section).getByLabelText("Model for review")).toBeInTheDocument();
    expect(within(section).queryByLabelText("Model for test")).toBeNull();
  });

  it("sets who decides and a step's model with one PATCH, keeping what else the task carries", async () => {
    const task = taskDetail({ executor_overrides: { ladder_start: 1, policy: { notification: "all" } } });
    const { section, fetchImpl } = await overrides(task);
    fireEvent.change(within(section).getByLabelText("Who decides merge approval"), { target: { value: "auto" } });
    await within(within(section).getByLabelText("Model for develop")).findByRole("option", { name: "claude-opus-5-5" });
    fireEvent.change(within(section).getByLabelText("Model for develop"), { target: { value: "claude-opus-5-5" } });
    fireEvent.click(within(section).getByRole("button", { name: "Save overrides" }));
    await waitFor(() => expect(calls(fetchImpl, "PATCH", PATCH)).toHaveLength(1));
    expect(calls(fetchImpl, "PATCH", PATCH)[0].body).toEqual({
      executor_overrides: {
        ladder_start: 1,
        policy: { notification: "all", merge_approval: "auto" },
        models: { develop: "claude-opus-5-5" },
      },
    });
    await waitFor(() => expect(taskReads(fetchImpl)).toBeGreaterThan(1));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
  });

  it("hides Start on when no role in the workflow has several models", async () => {
    const { section } = await overrides(taskDetail());
    await within(within(section).getByLabelText("Model for develop")).findByRole("option", { name: "claude-opus-5-5" });
    expect(within(section).queryByLabelText("Start on")).toBeNull();
  });

  it("starts every step on a model of its role's ladder, named by the model, and moves nothing else", async () => {
    const task = taskDetail({ executor_overrides: { models: { develop: "claude-opus-5-5" } } });
    const routes = taskRoutes({ task });
    const defs = routes["GET /api/v1/projects/foreman/definitions"];
    routes["GET /api/v1/projects/foreman/definitions"] = {
      ...defs,
      roles: defs.roles.map((role) =>
        role.id === "developer" ? { ...role, models: ["claude-sonnet-5-5", "claude-opus-5-5"] } : role,
      ),
    };
    const { section, fetchImpl } = await overrides(task, routes);
    const start = await within(section).findByLabelText("Start on");
    expect(start).toHaveValue("");
    await within(start).findByRole("option", { name: "claude-opus-5-5" });
    fireEvent.change(start, { target: { value: "claude-opus-5-5" } });
    fireEvent.click(within(section).getByRole("button", { name: "Save overrides" }));
    await waitFor(() => expect(calls(fetchImpl, "PATCH", PATCH)).toHaveLength(1));
    expect(calls(fetchImpl, "PATCH", PATCH)[0].body).toEqual({
      executor_overrides: { models: { develop: "claude-opus-5-5" }, ladder_start: "claude-opus-5-5" },
    });
  });

  it("offers in Start on only the models its roles list, not one the project merely knows", async () => {
    const routes = taskRoutes({ task: taskDetail() });
    const defs = routes["GET /api/v1/projects/foreman/definitions"];
    // The project knows three models; the developer lists two of them.
    routes["GET /api/v1/projects/foreman/definitions"] = {
      ...defs,
      vocabulary: { ...defs.vocabulary, models: ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"] },
      roles: defs.roles.map((role) =>
        role.id === "developer" ? { ...role, models: ["claude-sonnet-5-5", "claude-opus-5-5"] } : role,
      ),
    };
    const { section } = await overrides(taskDetail(), routes);
    const start = await within(section).findByLabelText("Start on");
    expect(within(start).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "The first model of each role",
      "claude-sonnet-5-5",
      "claude-opus-5-5",
    ]);
    expect(within(start).queryByRole("option", { name: "claude-haiku-5-5" })).toBeNull();
  });

  it("shows the model a task starts on, and takes it away", async () => {
    const task = taskDetail({ executor_overrides: { ladder_start: "claude-opus-5-5" } });
    const { section, fetchImpl } = await overrides(task);
    expect(within(section).getByLabelText("Start on")).toHaveValue("claude-opus-5-5");
    fireEvent.change(within(section).getByLabelText("Start on"), { target: { value: "" } });
    fireEvent.click(within(section).getByRole("button", { name: "Save overrides" }));
    await waitFor(() => expect(calls(fetchImpl, "PATCH", PATCH)).toHaveLength(1));
    expect(calls(fetchImpl, "PATCH", PATCH)[0].body).toEqual({ executor_overrides: {} });
  });

  it("clears what was set, in the older gates form too", async () => {
    const task = taskDetail({
      executor_overrides: { gates: { merge_approval: "human" }, models: { develop: "opus-5-5" } },
    });
    const { section, fetchImpl } = await overrides(task);
    expect(within(section).getByLabelText("Who decides merge approval")).toHaveValue("human");
    expect(within(section).getByLabelText("Model for develop")).toHaveValue("opus-5-5");
    fireEvent.change(within(section).getByLabelText("Who decides merge approval"), { target: { value: "" } });
    fireEvent.change(within(section).getByLabelText("Model for develop"), { target: { value: "" } });
    fireEvent.click(within(section).getByRole("button", { name: "Save overrides" }));
    await waitFor(() => expect(calls(fetchImpl, "PATCH", PATCH)).toHaveLength(1));
    expect(calls(fetchImpl, "PATCH", PATCH)[0].body).toEqual({ executor_overrides: {} });
  });

  it("shows the refusal as the API's sentence", async () => {
    const routes = taskRoutes();
    routes[`PATCH ${PATCH}`] = reply(400, { error: "Unknown workflow step 'develop' in executor_overrides.models.", code: "validation_error" });
    const { section } = await overrides(taskDetail(), routes);
    await within(within(section).getByLabelText("Model for develop")).findByRole("option", { name: "claude-opus-5-5" });
    fireEvent.change(within(section).getByLabelText("Model for develop"), { target: { value: "claude-opus-5-5" } });
    fireEvent.click(within(section).getByRole("button", { name: "Save overrides" }));
    expect(await within(section).findByRole("alert")).toHaveTextContent("Unknown workflow step 'develop' in executor_overrides.models.");
  });

  it("names this task as the source in Details once the task says so", async () => {
    const task = taskDetail({
      executor_overrides: { policy: { merge_approval: "auto" } },
      policy: { ...taskDetail().policy, merge_approval: { value: "auto", source: "task_override" } },
    });
    await overrides(task);
    const details = await detailsColumn();
    await waitFor(() => expect(details).toHaveTextContent("Foreman approves merges (this task)"));
  });
});

describe("Changes", () => {
  it("lists the files and shows the first file's diff, marked by sign as well as colour", async () => {
    const { fetchImpl } = await renderTask(`${BASE}/changes`);
    const list = await screen.findByRole("region", { name: /^Files/ });
    expect(list).toHaveTextContent(/Files\s*3\s*At b232eb1, against main at aaaaaaa/);
    // The files sit beside the diff, in their own scrolling list.
    expect(document.querySelector(".task-changes__files table")).not.toBeNull();
    expect(document.querySelector(".task-changes__diff")).not.toBeNull();
    const files = screen.getByRole("table", { name: "Files changed" });
    const picks = within(files).getAllByRole("button");
    expect(picks.map((button) => button.getAttribute("aria-pressed"))).toEqual(["true", "false", "false"]);
    expect(within(files).getAllByRole("row")[1]).toHaveTextContent("+12 −7");

    const diff = await screen.findByRole("table", { name: /Lines changed/ });
    const lines = diff.querySelectorAll("tbody tr");
    expect([...lines].map((line) => line.className)).toEqual([
      "diff__line diff__line--hunk",
      "diff__line diff__line--context",
      "diff__line diff__line--del",
      "diff__line diff__line--add",
    ]);
    expect(lines[2].querySelector(".diff__sign")).toHaveTextContent("−");
    expect(lines[2]).toHaveTextContent("old line");
    expect(lines[3].querySelector(".diff__sign")).toHaveTextContent("+");
    expect(calls(fetchImpl, "GET", diffUrl("foreman/builtins.py").slice(4))).toHaveLength(1);
  });

  it("shows another file when it is picked, and says when its diff was cut", async () => {
    const routes = taskRoutes();
    routes[diffUrl("tests/test_builtins.py")] = diffPayload("tests/test_builtins.py", BUILTINS_DIFF, { truncated: true, total_chars: 250000 });
    await renderTask(`${BASE}/changes`, routes);
    const files = await screen.findByRole("table", { name: "Files changed" });
    fireEvent.click(within(files).getByRole("button", { name: /tests\/test_builtins\.py/ }));
    expect(within(files).getByRole("button", { name: /tests\/test_builtins\.py/ })).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByText("This diff is 250,000 characters long; the first 200,000 are shown.")).toBeInTheDocument();
  });

  describe("going between the list and the diff", () => {
    /** The list and the diff where a browser would draw them; what the page scrolls to is recorded. */
    function drawnAt(places) {
      const real = Element.prototype.getBoundingClientRect;
      vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function rect() {
        const name = Object.keys(places).find((each) => this.classList.contains(each));
        return name ? { ...real.call(this).toJSON?.(), ...places[name] } : real.call(this);
      });
      const went = [];
      Element.prototype.scrollIntoView = function scrollIntoView() {
        went.push(this);
      };
      return went;
    }
    afterEach(() => {
      vi.restoreAllMocks();
      delete Element.prototype.scrollIntoView;
    });

    const open = async () => {
      const routes = taskRoutes();
      routes[diffUrl("tests/test_builtins.py")] = diffPayload("tests/test_builtins.py", BUILTINS_DIFF);
      await renderTask(`${BASE}/changes`, routes);
      return within(await screen.findByRole("table", { name: "Files changed" })).getByRole("button", { name: "tests/test_builtins.py" });
    };

    it("goes to the diff under the list, and Files goes back to the picked file", async () => {
      const went = drawnAt({ "task-changes__files": { left: 0, top: 200 }, "task-changes__diff": { left: 0, top: 900 } });
      const file = await open();
      expect(went).toEqual([]);
      fireEvent.click(file);
      expect(await screen.findByRole("heading", { name: "tests/test_builtins.py" })).toHaveFocus();
      expect(went).toEqual([document.querySelector(".task-changes__diff")]);
      fireEvent.click(screen.getByRole("button", { name: "Files" }));
      expect(file).toHaveFocus();
      expect(went[1]).toBe(file);
    });

    it("leaves the list where it is when the diff is beside it, and brings a diff read past its start back", async () => {
      const places = { "task-changes__files": { left: 0, top: 200 }, "task-changes__diff": { left: 300, top: 200 } };
      const went = drawnAt(places);
      const file = await open();
      file.focus();
      fireEvent.click(file);
      await screen.findByRole("heading", { name: "tests/test_builtins.py" });
      expect(file).toHaveFocus();
      expect(went).toEqual([]);
      places["task-changes__diff"].top = -500;
      fireEvent.click(file);
      await waitFor(() => expect(went).toEqual([document.querySelector(".task-changes__diff")]));
      expect(file).toHaveFocus();
    });
  });

  it("copies the path of the file whose diff is shown", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { ...window.navigator, clipboard: { writeText } });
    try {
      await renderTask(`${BASE}/changes`);
      fireEvent.click(await screen.findByRole("button", { name: "Copy path" }));
      expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument();
      expect(writeText).toHaveBeenCalledWith("foreman/builtins.py");
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("draws a long diff in blocks, all of them as wide as the longest line", async () => {
    const lines = Array.from({ length: 249 }, (_, index) => `+line ${index}`);
    lines[200] = `+\t${"x".repeat(500)}`;
    const routes = taskRoutes();
    routes[diffUrl("foreman/builtins.py")] = diffPayload("foreman/builtins.py", `@@ -0,0 +1,249 @@\n${lines.join("\n")}\n`);
    await renderTask(`${BASE}/changes`, routes);
    const diff = await screen.findByRole("table", { name: /Lines changed/ });
    // Every line is there; only whole blocks may be left out of the drawing.
    expect([...diff.tBodies].map((body) => [body.rows.length, body.className])).toEqual([
      [100, "diff__block"],
      [100, "diff__block"],
      [50, ""],
    ]);
    expect(diff.style.getPropertyValue("--diff-longest")).toBe("508");
    // What scrolls sideways is reached by the keyboard.
    expect(screen.getByRole("group", { name: "Diff" })).toHaveAttribute("tabindex", "0");
  });

  it("measures a line whose characters are not one wide, again once its face has arrived", async () => {
    // A character is 7px; the line is 70px in the face at hand, then 210px in its own.
    let wide = 70;
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function rect() {
      const width = this.parentElement?.className === "diff__ruler" ? (this.textContent === "0" ? 7 : wide) : 0;
      return { width, left: 0, top: 0, right: width, bottom: 0, height: 0 };
    });
    let arrive;
    document.fonts = { status: "loading", ready: new Promise((resolve) => (arrive = resolve)) };
    try {
      const routes = taskRoutes();
      routes[diffUrl("foreman/builtins.py")] = diffPayload("foreman/builtins.py", "@@ -0,0 +1,2 @@\n+船船船船\n+ab\n");
      await renderTask(`${BASE}/changes`, routes);
      const diff = await screen.findByRole("table", { name: /Lines changed/ });
      // The hunk's own line, "@@ -0,0 +1,2 @@", is 15 characters.
      expect(diff.style.getPropertyValue("--diff-longest")).toBe("15");
      wide = 210;
      arrive();
      await waitFor(() => expect(diff.style.getPropertyValue("--diff-longest")).toBe("30"));
      expect(document.querySelector(".diff__ruler")).toBeNull();
    } finally {
      vi.restoreAllMocks();
      delete document.fonts;
    }
  });

  it("says a binary file has no lines", async () => {
    const routes = taskRoutes();
    routes[diffUrl("docs/shot.png")] = diffPayload("docs/shot.png", "", { status: "added" });
    await renderTask(`${BASE}/changes`, routes);
    const files = await screen.findByRole("table", { name: "Files changed" });
    fireEvent.click(within(files).getByRole("button", { name: /docs\/shot\.png/ }));
    expect(await screen.findByText("A binary file. There are no lines to show.")).toBeInTheDocument();
  });

  it("says why there is nothing to show when the branch changed nothing", async () => {
    await renderTask(
      `${BASE}/changes`,
      taskRoutes({ changes: changesPayload({ files: [], totals: { files: 0, added: 0, deleted: 0 }, empty_reason: "The task has no branch yet." }) }),
    );
    expect(await screen.findByText("The task has no branch yet.")).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Files changed" })).toBeNull();
  });
});

describe("Changes, a long list", () => {
  const many = [
    ...["a.py", "b.py", "c.py", "d.py", "e.py", "f.py"].map((name) => `foreman/dashboard/${name}`),
    ...["g.py", "h.py"].map((name) => `foreman/engine/${name}`),
    ...["test_a.py", "test_b.py", "test_c.py"].map((name) => `tests/${name}`),
    "README.md",
  ].map((path) => ({ path, status: "modified", added: 2, deleted: 1, binary: false, old_path: null }));
  const routes = () => {
    const all = taskRoutes({ changes: changesPayload({ files: many, totals: { files: 12, added: 24, deleted: 12 } }) });
    for (const file of many) all[diffUrl(file.path)] = diffPayload(file.path, BUILTINS_DIFF);
    return all;
  };

  it("offers the folders, narrows to one, and widens again from the breadcrumb", async () => {
    await renderTask(`${BASE}/changes`, routes());
    const files = await screen.findByRole("table", { name: "Files changed" });
    expect(within(files).getAllByRole("row")).toHaveLength(13);
    const folders = screen.getByRole("list", { name: "Folders" });
    expect(within(folders).getAllByRole("button").map((button) => button.textContent)).toEqual([
      "foreman8 files+16 −8",
      "tests3 files+6 −3",
    ]);

    fireEvent.click(within(folders).getByRole("button", { name: /foreman/ }));
    expect(within(files).getAllByRole("row")).toHaveLength(9);
    // Inside a folder, names are shown from that folder down.
    expect(within(files).getByRole("button", { name: "dashboard/a.py" })).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole("list", { name: "Folders" })).getByRole("button", { name: /engine/ }));
    expect(within(files).getAllByRole("row")).toHaveLength(3);

    const crumbs = screen.getByRole("navigation", { name: "Folder" });
    expect(crumbs).toHaveTextContent("All filesforemanengine");
    fireEvent.click(within(crumbs).getByRole("button", { name: "foreman" }));
    expect(within(files).getAllByRole("row")).toHaveLength(9);
    fireEvent.click(within(crumbs).getByRole("button", { name: "All files" }));
    expect(within(files).getAllByRole("row")).toHaveLength(13);
  });

  it("keeps the picked file when the list is narrowed to another folder", async () => {
    await renderTask(`${BASE}/changes`, routes());
    const files = await screen.findByRole("table", { name: "Files changed" });
    fireEvent.click(within(files).getByRole("button", { name: "README.md" }));
    expect(await screen.findByRole("heading", { name: "README.md" })).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole("list", { name: "Folders" })).getByRole("button", { name: /tests/ }));
    expect(screen.getByRole("heading", { name: "README.md" })).toBeInTheDocument();
  });
});

describe("Checks", () => {
  describe("beside the checks", () => {
    const WORKFLOW = "GET /api/v1/projects/foreman/workflow";
    const requirements = [
      { id: "tests", text: "Passing test evidence" },
      { id: "code-review", text: "An approved code review" },
    ];
    async function details(task, digest = "d1") {
      const routes = taskRoutes({ task });
      routes[WORKFLOW] = { ...routes[WORKFLOW], digest, requirements };
      const { fetchImpl } = await renderTask(`${BASE}/checks`, routes);
      const column = await screen.findByRole("complementary", { name: "About these checks" });
      await waitFor(() => expect(calls(fetchImpl, "GET", WORKFLOW.slice(4))).not.toHaveLength(0));
      return column;
    }

    it("says what the merge requires and who decides it", async () => {
      const column = await details(taskDetail({ workflow: { id: "development", digest: "d1" } }));
      await waitFor(() => expect(column).toHaveTextContent(/Required\s*Tests, code review/));
      expect(column).toHaveTextContent(/Decides\s*A user approves merges/);
      expect(within(column).getByRole("region", { name: "Merge" })).toBeInTheDocument();
    });

    it("does not say what is required by a workflow the task did not start with", async () => {
      const column = await details(taskDetail({ workflow: { id: "development", digest: "d0" } }));
      expect(column).toHaveTextContent(/Decides/);
      expect(column).not.toHaveTextContent("Required");
    });
  });

  it("keeps facts and claims in separate tables, then evidence files", async () => {
    await renderTask(`${BASE}/checks`);
    const facts = await screen.findByRole("table", { name: "Measured by Foreman" });
    const claims = screen.getByRole("table", { name: "Reported by an agent" });
    const firstCells = (table) =>
      within(table)
        .getAllByRole("row")
        .slice(1)
        .map((row) => within(row).getAllByRole("cell")[0].textContent);
    expect(firstCells(facts)).toEqual(["Tests", "Branch", "Size of change"]);
    expect(firstCells(claims)).toEqual(["Review", "Criterion 1", "Criterion 2"]);
    // The commit and how long are in their own columns; the output's last line ("OK") is not repeated.
    expect(facts).toHaveTextContent(/Tests passed\s*b232eb1\s*1 min 54 s/);
    expect(facts).not.toHaveTextContent("Ran 1221 tests in 114.2s OK");
    expect(facts).toHaveTextContent("Up to date with main");
    expect(facts).toHaveTextContent("3 files, +118 −7");
    expect(facts).not.toHaveTextContent("Review");
    expect(claims).toHaveTextContent("Approved");
    expect(claims).toHaveTextContent("Clean change, tests cover it.");
    expect(claims).toHaveTextContent("Covered by review");
    // The review is named by its role; the commit it approved is said once, on its row.
    expect(claims).toHaveTextContent(/by Code reviewer/);
    expect(claims).not.toHaveTextContent("sonnet-5-5");
    expect(claims).not.toHaveTextContent("Code review approved");
    expect(claims).not.toHaveTextContent("Size of change");
    expect(screen.queryByText(/judged/i)).toBeNull();
    // A criterion's `code` is formatted as it is on the Overview.
    expect(claims).not.toHaveTextContent("`");
    // No evidence files: nothing to say about them.
    expect(screen.queryByRole("heading", { name: "Evidence files" })).toBeNull();
  });

  it("says how many tests ran when the command reported them", async () => {
    const checks = checksPayload();
    checks.facts.tests.counts = { tests: 1221, passed: 1220, failed: 0, skipped: 1, failed_tests: [] };
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const facts = await screen.findByRole("table", { name: "Measured by Foreman" });
    const row = within(facts).getAllByRole("row")[1];
    expect(row).toHaveTextContent(/Passed\s*1,220 passed, 1 skipped\s*b232eb1\s*1 min 54 s/);
    expect(within(row).queryByRole("list", { name: "Failed tests" })).toBeNull();
  });

  it("says that the tests passed on a later run, and names the unstable ones", async () => {
    const checks = checksPayload();
    checks.facts.tests.passed_later = {
      run_number: 2,
      failures: [{ at: "2026-12-27T10:00:00Z", ended: "tests_failed", exit_code: 1, not_shown: 0 }],
      changed_tests: [{ suite: "tests.test_shop", name: "test_checkout" }],
    };
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const row = within(await screen.findByRole("table", { name: "Measured by Foreman" })).getAllByRole("row")[1];
    expect(row).toHaveTextContent("Passed on the second run on this commit, with no change in between. 1 unstable test: failed then, passed now.");
    expect(within(row).getByRole("list", { name: "Unstable tests" })).toHaveTextContent("test_checkout tests.test_shop");
  });

  it("says it beside the merge's decision too", async () => {
    const checks = checksPayload();
    checks.facts.tests.passed_later = {
      run_number: 2,
      failures: [{ at: "2026-12-27T10:00:00Z", ended: "no_test_named", exit_code: 1 }],
      changed_tests: [],
    };
    await renderTask(BASE, taskRoutes({ checks }));
    expect(await screen.findByText("Passed on the second run on this commit, with no change in between.")).toHaveClass("tone-attention");
    expect(decision()).toHaveTextContent("An earlier run failed and no report named a test.");
  });

  const planned = (outcome, ...checks) => ({ outcome, checks: checks.map(([how, was, detail = ""]) => ({ criterion: "c", how, outcome: was, detail })) });

  it("names the checks of the plan that did not run, though the command ended well", async () => {
    const checks = checksPayload();
    checks.facts.tests = {
      ...checks.facts.tests,
      status: "failed",
      plan_checks: planned("failed", ["tests/test_a.py::test_x", "skipped"], ["tests/test_a.py::test_y", "passed"]),
    };
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const row = within(await screen.findByRole("table", { name: "Measured by Foreman" })).getAllByRole("row")[1];
    expect(row).toHaveTextContent("Failed");
    expect(within(row).getByText("1 of the plan's 2 test checks did not pass.")).toHaveClass("tone-failed");
    const list = within(row).getByRole("list", { name: "The plan's checks" });
    expect(list).toHaveTextContent("tests/test_a.py::test_x skipped");
    expect(list).not.toHaveTextContent("test_y");
  });

  it("never says a check passed that Foreman could not match with the report", async () => {
    const checks = checksPayload();
    checks.facts.tests.plan_checks = planned("not_matched", ["tests/test_a.py::test_x", "not_matched", "the test command wrote no report"]);
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const row = within(await screen.findByRole("table", { name: "Measured by Foreman" })).getAllByRole("row")[1];
    expect(within(row).getByText("Foreman could not tell whether 1 of the plan's 1 test check ran and passed.")).toHaveClass("tone-attention");
    expect(row).toHaveTextContent("could not be matched: the test command wrote no report");
  });

  it("says beside the merge's decision what is not known of the plan's checks", async () => {
    const checks = checksPayload();
    checks.facts.tests.plan_checks = planned("not_matched", ["tests/test_a.py::test_x", "not_matched"]);
    await renderTask(BASE, taskRoutes({ checks }));
    expect(await screen.findByText("Foreman could not tell whether 1 of the plan's 1 test check ran and passed.")).toHaveClass("tone-attention");
    expect(decision()).toHaveTextContent("tests/test_a.py::test_x");
  });

  it("says that the plan's checks all passed", async () => {
    const checks = checksPayload();
    checks.facts.tests.plan_checks = planned("passed", ["tests/test_a.py::test_x", "passed"], ["tests/test_a.py::test_y", "passed"]);
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const row = within(await screen.findByRole("table", { name: "Measured by Foreman" })).getAllByRole("row")[1];
    expect(row).toHaveTextContent("The plan's 2 test checks all ran and passed.");
    expect(within(row).queryByRole("list", { name: "The plan's checks" })).toBeNull();
  });

  const before = (outcome, checks, more = {}) => ({
    outcome,
    checks: checks.map(([how, was, failure]) => ({ criterion: "c", how, outcome: was, detail: "", ...(failure ? { failure } : {}) })),
    ...more,
  });
  const beforeRow = async () =>
    (await screen.findByText("Plan's checks before the work")).closest("tr");

  it("shows that the plan's checks failed before the work, and how each did", async () => {
    const checks = checksPayload();
    checks.facts.plan_checks_before = before("shown", [["tests/test_a.py::test_x", "failed", "ModuleNotFoundError: shop"]], { commit: "abcdef1234567" });
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const row = await beforeRow();
    expect(row).toHaveTextContent("Failed first");
    expect(row).toHaveTextContent("The plan's 1 test check failed before the work started, as a check must.");
    expect(row).toHaveTextContent("abcdef1");
    expect(row).not.toHaveTextContent("ModuleNotFoundError");
    fireEvent.click(within(row).getByRole("button", { name: "How it failed" }));
    expect(within(row).getByLabelText("How tests/test_a.py::test_x failed")).toHaveTextContent("ModuleNotFoundError: shop");
  });

  it("says that the plan's checks were not shown to fail first, on Checks and beside the decision", async () => {
    const checks = checksPayload();
    checks.facts.plan_checks_before = before("not_shown", [["tests/test_a.py::test_x", "not_run"]], { why: "the project has no `chosen_tests_command`" });
    const { unmount } = await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const row = await beforeRow();
    expect(row).toHaveTextContent("Not shown");
    expect(row).toHaveTextContent("The plan's 1 test check was not shown to fail before the work started: the project has no chosen_tests_command.");
    expect(row).not.toHaveTextContent("Failed first");
    unmount();
    await renderTask(BASE, taskRoutes({ checks }));
    expect(await screen.findByText("The plan's checks were not shown to fail before the work")).toBeInTheDocument();
  });

  it("has no such row for a task whose plan has no test check", async () => {
    await renderTask(`${BASE}/checks`, taskRoutes({ checks: checksPayload() }));
    await screen.findByRole("table", { name: "Measured by Foreman" });
    expect(screen.queryByText("Plan's checks before the work")).toBeNull();
  });

  it("calls no test unstable for a run that timed out", async () => {
    const checks = checksPayload();
    checks.facts.tests.passed_later = {
      run_number: 3,
      failures: [{ at: "2026-12-27T10:00:00Z", ended: "timed_out" }, { at: "2026-12-27T10:10:00Z", ended: "not_run" }],
      changed_tests: [],
    };
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const row = within(await screen.findByRole("table", { name: "Measured by Foreman" })).getAllByRole("row")[1];
    expect(row).toHaveTextContent("Passed on the third run on this commit");
    expect(row).toHaveTextContent("An earlier run timed out, which says nothing about a test. An earlier run could not be started or finished");
    expect(row).not.toHaveTextContent(/unstable/i);
  });

  it("names the tests that failed", async () => {
    const checks = checksPayload();
    checks.facts.tests = {
      ...checks.facts.tests,
      status: "failed",
      exit_code: 1,
      duration_seconds: 12,
      counts: {
        tests: 186,
        passed: 183,
        failed: 53,
        skipped: 0,
        failed_tests: [
          { suite: "tests.test_api.ApiTests", name: "test_token_is_required" },
          { suite: "", name: "test_alone" },
        ],
      },
    };
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const facts = await screen.findByRole("table", { name: "Measured by Foreman" });
    const row = within(facts).getAllByRole("row")[1];
    expect(row).toHaveTextContent(/Failed\s*53 of 186 tests failed \(exit code 1\).*b232eb1\s*12 s$/);
    const failed = within(row).getByRole("list", { name: "Failed tests" });
    const items = within(failed).getAllByRole("listitem").map((item) => item.textContent);
    expect(items).toEqual(["test_token_is_required tests.test_api.ApiTests", "test_alone ", "and 51 more"]);
  });

  it("strips numbered prefixes from criteria so they are not double-numbered", async () => {
    const checks = checksPayload();
    checks.claims.criteria = [
      { criterion: "1. First `rule` holds", status: "covered", evidence: "See **review**" },
      { criterion: "2) Second rule holds", status: "unverified", evidence: "Checked `a.py`" },
    ];
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const claims = await screen.findByRole("table", { name: "Reported by an agent" });
    expect(claims).toHaveTextContent("Criterion 1");
    expect(claims).toHaveTextContent("First rule holds");
    expect(claims).not.toHaveTextContent("1. First");
    expect(claims).not.toHaveTextContent("2) Second");
    expect(claims).not.toHaveTextContent("`");
  });

  it("does not call tests that ran with uncommitted changes passed", async () => {
    const checks = checksPayload();
    checks.facts.tests = { ...checks.facts.tests, status: "uncommitted", exit_code: 0 };
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const facts = await screen.findByRole("table", { name: "Measured by Foreman" });
    expect(facts).toHaveTextContent("Not of the commit");
    expect(facts).toHaveTextContent("there were uncommitted changes");
  });

  it("says when nothing was claimed and the tests did not run", async () => {
    const checks = checksPayload();
    checks.facts.tests = { status: "not_run", exit_code: null, duration_seconds: null, command: null, result_line: null, commit: null, head_sha: null };
    checks.claims = { reviews: [], criteria: [] };
    await renderTask(`${BASE}/checks`, taskRoutes({ checks }));
    const facts = await screen.findByRole("table", { name: "Measured by Foreman" });
    expect(facts).toHaveTextContent("Not run");
    expect(screen.queryByRole("table", { name: "Reported by an agent" })).toBeNull();
    expect(screen.getByText("No agent has reported on this task yet.")).toBeInTheDocument();
  });
});

describe("Activity", () => {
  it("says how many tests a test step ran, in the table, its result and its story", async () => {
    const report = { tests: 1221, passed: 1220, failed: 0, skipped: 1 };
    const routes = taskRoutes({
      runs: [runItem("run-2", "test", { role_id: "_builtin:run_tests", backend: "builtin", model: null, outcome: "success", tests: report })],
    });
    routes[outputUrl("run-2")] = outputPayload("run-2", "", {
      prompt: null,
      transcript: [
        { at: on("11-11"), kind: "engine.test_started", text: "", data: { command: "make test" } },
        { at: on("11-11"), kind: "engine.test_run", text: "", data: { exit_code: 0, duration_seconds: 114.2, head_sha: COMMIT, report: { ...report, files: 2 } } },
      ],
    });
    await renderTask(`${BASE}/activity`, routes);
    const table = await screen.findByRole("table", { name: "Steps" });
    expect(within(table).getAllByRole("row")[1]).toHaveTextContent("1,220 passed, 1 skipped");
    const facts = await screen.findByRole("complementary", { name: "About this step" });
    expect(facts).toHaveTextContent(/Result\s*1,220 passed, 1 skipped/);
    const story = screen.getByRole("list", { name: "What happened" });
    expect(story).toHaveTextContent("1,220 tests passed (1 skipped) in 1 min 54 s at b232eb1");
  });

  it("shows the developer's report in the develop step's details, beside its story", async () => {
    const report = {
      kind: "developer_report",
      fields: {
        summary: "Added the loader.",
        criteria: [{ criterion: "The loader rejects a bad declaration", verification: "pytest tests/x.py: 3 passed", verified: true }],
        not_verified: ["The page was not opened."],
        beyond_task: [],
        docs_touched: ["docs/adr/ADR-0042.md"],
        follow_ups: [],
      },
    };
    const routes = taskRoutes({
      runs: [
        runItem("run-4", "review", { role_id: "code_reviewer", outcome: "approve" }),
        runItem("run-1", "develop", { record: report }),
      ],
    });
    routes[outputUrl("run-1")] = outputPayload("run-1", "Implemented the loader.");
    await renderTask(`${BASE}/activity?run=run-1`, routes);
    const shown = await screen.findByRole("region", { name: "Developer's report" });
    expect(shown).toHaveTextContent("Added the loader.");
    expect(within(shown).getByRole("list", { name: "Acceptance criteria" })).toHaveTextContent("pytest tests/x.py: 3 passed");
    expect(within(shown).getByRole("list", { name: "Docs touched" })).toHaveTextContent("docs/adr/ADR-0042.md");
    expect(screen.getByRole("heading", { name: "Develop" })).toBeInTheDocument();
    expect(await screen.findByText("Implemented the loader.")).toBeInTheDocument();
    // A step with no record shows no report.
    fireEvent.click(within(screen.getByRole("table", { name: "Steps" })).getAllByRole("row")[1]);
    await screen.findByRole("heading", { name: "Review" });
    expect(screen.queryByRole("region", { name: "Developer's report" })).toBeNull();
  });

  it("shows the review's verdict per criterion, and its findings with their severities, in the review step's details", async () => {
    const verdict = {
      kind: "review_verdict",
      fields: {
        criteria: [
          {
            criterion: "The loader rejects a bad declaration",
            status: "verified",
            evidence: "records.py:112",
            ran: ["pytest tests/test_records.py"],
            read: ["foreman/definitions/records.py"],
            from_report: false,
          },
        ],
        findings: [{ severity: "S3", finding: "The helper has no docstring." }],
      },
    };
    const routes = taskRoutes({
      runs: [
        runItem("run-4", "review", { role_id: "code_reviewer", outcome: "approve", record: verdict }),
        runItem("run-1", "develop"),
      ],
    });
    routes[outputUrl("run-4")] = {
      ...outputPayload("run-4", "APPROVE"),
      confirmed_commands: ["pytest tests/test_records.py"],
    };
    await renderTask(`${BASE}/activity?run=run-4`, routes);
    const shown = await screen.findByRole("region", { name: "Review verdict" });
    // How it was checked: the command as code, marked as one Foreman saw run, and the file read.
    const basis = within(shown).getByLabelText("How it was checked");
    expect(within(basis).getByText("pytest tests/test_records.py").tagName).toBe("CODE");
    expect(basis).toHaveTextContent("Foreman saw it run");
    expect(basis).toHaveTextContent("foreman/definitions/records.py");
    expect(within(shown).getByRole("list", { name: "Criteria checked" })).toHaveTextContent("The loader rejects a bad declaration");
    expect(within(shown).getByRole("list", { name: "Criteria checked" })).toHaveTextContent("Verified");
    expect(within(shown).getByRole("list", { name: "Findings" })).toHaveTextContent("S3 The helper has no docstring.");
    expect(screen.getByRole("heading", { name: "Review" })).toBeInTheDocument();
    // A step with no verdict shows none.
    fireEvent.click(within(screen.getByRole("table", { name: "Steps" })).getAllByRole("row")[2]);
    await screen.findByRole("heading", { name: "Develop" });
    expect(screen.queryByRole("region", { name: "Review verdict" })).toBeNull();
  });

  it("lists runs newest first and shows the picked run: its story, beginning with its prompt, and its facts", async () => {
    const { fetchImpl } = await renderTask(`${BASE}/activity`);
    const table = await screen.findByRole("table", { name: "Steps" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getAllByRole("cell")[1].textContent)).toEqual(["Review", "Test"]);
    expect(rows[0]).toHaveTextContent("Approved");
    expect(rows[1]).toHaveTextContent("Foreman");
    // The commit the branch was at after each run; none for the engine's test run.
    expect(rows[0]).toHaveTextContent("b232eb1");
    expect(within(rows[1]).getAllByRole("cell")[4].textContent).toBe("");
    // The count is of the steps listed; the spend is the task's.
    const heading = screen.getByRole("heading", { name: /^Steps/ }).closest(".section-heading");
    expect(heading).toHaveTextContent(/^Steps\s*2\s*\$0\.72 in all$/);
    expect(within(heading).getByText("$0.72")).toHaveClass("figures");

    expect(await screen.findByText("Reviewed the change.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Review" })).toBeInTheDocument();
    // The story begins when Foreman sends the agent its prompt: a line like the others.
    const story = screen.getByRole("list", { name: "What happened" });
    const first = within(story).getAllByRole("listitem")[0];
    expect(first).toHaveTextContent("Sent the prompt, 1 line");
    expect(first).toHaveTextContent("The prompt of run-3");
    // Its facts beside it: how it ended, the commit it was about, who, the model, the time and cost, what came next.
    const facts = screen.getByRole("complementary", { name: "About this step" });
    expect(facts).toHaveTextContent(/Result\s*Approved/);
    expect(facts).toHaveTextContent(/Commit\s*b232eb1/);
    expect(facts).toHaveTextContent(/By\s*Developer/);
    expect(facts).toHaveTextContent(/Model\s*sonnet-5-5/);
    expect(facts).toHaveTextContent(/Took\s*7 s/);
    expect(facts).toHaveTextContent(/Spend\s*\$0\.12, 1K tokens/);
    expect(within(facts).getByText("$0.12, 1K tokens")).toHaveClass("figures");
    expect(within(facts).getByRole("button", { name: "Download the transcript" })).toBeInTheDocument();
    expect(screen.queryByText(/No prompt was recorded/)).toBeNull();

    // No caret on a row: what a run shows is under the list, not under its row.
    expect(table.querySelector(".caret")).toBeNull();
    expect(rows[0]).toHaveClass("table__row--selected");

    // Pressing anywhere on a run's row picks it, not only its time.
    fireEvent.click(within(rows[1]).getAllByRole("cell")[1]);
    expect(await screen.findByText("Ran 1221 tests")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Test" })).toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "About this step" })).toHaveTextContent(/By\s*Foreman/);

    expect(within(rows[1]).getByRole("button")).toHaveAttribute("aria-pressed", "true");
    expect(rows[1]).toHaveClass("table__row--selected");
    expect(rows[0]).not.toHaveClass("table__row--selected");
    expect(calls(fetchImpl, "GET", outputUrl("run-2").slice(4))).toHaveLength(1);
    // The run after it is named among its facts, and picking it there shows it.
    fireEvent.click(within(screen.getByRole("complementary", { name: "About this step" })).getByRole("button", { name: "Review" }));
    expect(await screen.findByText("Reviewed the change.")).toBeInTheDocument();
    expect(rows[0]).toHaveClass("table__row--selected");

    fireEvent.click(within(rows[0]).getByRole("button"));
    expect(await screen.findByText("Reviewed the change.")).toBeInTheDocument();
  });

  it("opens at the run a link names, with a send-back's reason on hover, and the attempt after it names it", async () => {
    const routes = taskRoutes({
      runs: [
        runItem("run-3", "review", {
          role_id: "code_reviewer",
          outcome: "steer",
          outcome_detail: "The log can still contain the host and port.",
        }),
        runItem("run-2", "test", { role_id: "_builtin:run_tests", backend: "builtin", model: null, outcome: "success" }),
      ],
    });
    await renderTask(`${BASE}/activity?run=run-2`, routes);
    const table = await screen.findByRole("table", { name: "Steps" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows[1]).toHaveClass("table__row--selected");
    expect(await screen.findByText("Ran 1221 tests")).toBeInTheDocument();
    // One line per row: the reason is on hover, not under the row.
    expect(within(rows[0]).getByText("Sent back")).toHaveAttribute("title", "The log can still contain the host and port.");
    expect(rows[0]).not.toHaveTextContent("The log can");
    expect(rows[1]).toHaveTextContent(/Foreman/);
    expect(within(rows[1]).getByText("Passed")).toBeInTheDocument();

    // Picking the send-back shows what the reviewer wrote, and that it sent the task back.
    fireEvent.click(within(rows[0]).getByText("Sent back"));
    expect(await screen.findByText("Reviewed the change.")).toBeInTheDocument();
    expect(screen.getByRole("complementary", { name: "About this step" })).toHaveTextContent(/Result\s*Sent back/);
  });

  it("reads the list again in place when a step is registered: rows stay, the new one opens, the pick is kept", async () => {
    const routes = taskRoutes({
      task: taskDetail({ status: "in_progress", workflow_current_step: "merge", awaiting_human_gate: false, gate_policy: null, blocked_kind: null }),
    });
    const { fetchImpl } = await renderTask(`${BASE}/activity`, routes);
    const table = await screen.findByRole("table", { name: "Steps" });
    const firstRow = within(table).getAllByRole("row")[1];
    // The person goes back to the earlier run.
    fireEvent.click(within(table).getAllByRole("row")[2]);
    expect(await screen.findByText("Ran 1221 tests")).toBeInTheDocument();
    const shown = document.querySelector("#run-output");

    // A new step is registered while they read.
    const before = fetchImpl.routes[RUNS_URL];
    fetchImpl.routes[RUNS_URL] = { ...before, runs: [runItem("run-9", "merge", { backend: "builtin", model: null }), ...before.runs], total: before.total + 1 };
    fetchImpl.routes[outputUrl("run-9")] = outputPayload("run-9", "Merged.");
    const source = fetchImpl.EventSource.sources.find((entry) => entry.url === "/api/v1/projects/foreman/stream");
    source.emit({ type: "event", event: { id: "e20", task_id: TASK_ID } });
    await waitFor(() => expect(within(screen.getByRole("table", { name: "Steps" })).getAllByRole("row")).toHaveLength(4), { timeout: 3000 });

    const rows = within(screen.getByRole("table", { name: "Steps" })).getAllByRole("row").slice(1);
    // The row that was there is the same element, the new one is marked as arrived, and nothing went blank.
    expect(rows[1]).toBe(firstRow);
    expect(rows[0]).toHaveClass("table__row--arrived");
    expect(rows[1]).not.toHaveClass("table__row--arrived");
    // What the person picked is still what is shown, untouched.
    expect(document.querySelector("#run-output")).toBe(shown);
    expect(screen.getByRole("heading", { name: "Test" })).toBeInTheDocument();
    expect(rows[2]).toHaveClass("table__row--selected");
  });

  it("pages 25 runs at a time with Earlier", async () => {
    const all = Array.from({ length: 30 }, (_, index) => runItem(`run-${index}`, index % 2 ? "test" : "develop"));
    const routes = taskRoutes();
    routes[RUNS_URL] = { runs: all.slice(0, 25), total: 30, limit: 25, offset: 0 };
    routes[`GET /api/v1/tasks/${TASK_ID}/runs?limit=25&offset=25`] = { runs: all.slice(25), total: 30, limit: 25, offset: 25 };
    routes[outputUrl("run-0")] = outputPayload("run-0", "First output", { prompt: null, transcript: [] });
    await renderTask(`${BASE}/activity`, routes);
    const table = await screen.findByRole("table", { name: "Steps" });
    expect(within(table).getAllByRole("row")).toHaveLength(26);
    expect(await screen.findByText("This run recorded nothing to read.")).toBeInTheDocument();
    expect(screen.queryByText(/No prompt was recorded/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
    await waitFor(() => expect(within(screen.getByRole("table", { name: "Steps" })).getAllByRole("row")).toHaveLength(31));
    expect(screen.queryByRole("button", { name: "Earlier" })).toBeNull();
  });

  it("omits $0.00 in all when there are no runs and warns when a deep-linked run is not shown", async () => {
    const zeroTask = taskDetail({ totals: { total_cost_usd: 0, total_token_count: 0 } });
    await renderTask(`${BASE}/activity`, taskRoutes({ task: zeroTask, runs: [] }));
    const heading = (await screen.findByRole("heading", { name: /^Steps/ })).closest(".section-heading");
    expect(heading).not.toHaveTextContent("$0.00 in all");

    await renderTask(`${BASE}/activity?run=run-missing`, taskRoutes());
    expect(await screen.findByText("That step was not found on this task.")).toBeInTheDocument();
  });

  it("tells the run as one kind of line, with its facts beside it and the whole record to download", async () => {
    const at = "2026-11-12T18:27:39Z";
    const routes = taskRoutes({
      runs: [
        runItem("run-3", "review", { role_id: "code_reviewer", outcome: "approve", commit_sha: null, attempt: 2 }),
        runItem("run-2", "develop", { role_id: "developer", outcome: "done" }),
        runItem("run-1", "review", { role_id: "code_reviewer", outcome: "steer", outcome_detail: "Fix the log." }),
      ],
    });
    routes[outputUrl("run-3")] = outputPayload("run-3", "", {
      transcript: [
        { at, kind: "workflow.step_started", text: "", data: { step: "review", visit_count: 2 } },
        { at, kind: "workflow.model_selected", text: "", data: { model: "sonnet-5-5", source: "role" } },
        { at, kind: "engine.role_policy", text: "", data: { allowed_tools: ["Read", "Grep", "Glob"], disallowed_tools: [] } },
        { at, kind: "agent.started", text: "", data: { command: "claude --print" } },
        { at, kind: "agent.file_change", text: "", data: { tool: "Read", path: "/r/.foreman/worktrees/FOR-9/foreman/builtins.py" } },
        { at, kind: "agent.command", text: "", data: { command: "git diff main" } },
        { at, kind: "agent.tool_result", text: "", data: { is_error: true, preview: "Error: No such tool available: Bash." } },
        { at, kind: "agent.rate_limit", text: "", data: { rate_limit_type: "seven_day", status: "allowed_warning" } },
        { at, kind: "agent.message", text: "", data: { phase: "assistant", text: "APPROVE\n\nThe change does **what** the task asks." } },
        { at, kind: "engine.context_write", text: "", data: { path: ".foreman/context.md" } },
        { at, kind: "engine.review_recorded", text: "", data: { head_sha: "c248621ae45e", outcome: "approve" } },
        { at, kind: "engine.sprint_ready", text: "", data: { sprint_id: "s" } },
        { at, kind: "workflow.step_completed", text: "", data: { step: "review", outcome: "approve" } },
        { at, kind: "workflow.transition", text: "", data: { to_step: "merge_approval" } },
      ],
      raw_entries: 2,
    });
    routes[`${outputUrl("run-3")}?raw=true`] = outputPayload("run-3", "", {
      transcript: [
        { at, kind: "agent.raw_output", stream: "stdout", text: '{"type":"system"}', data: null },
        { at, kind: "agent.raw_output", stream: "stdout", text: '{"type":"result"}', data: null },
      ],
      raw_entries: 2,
      raw_included: true,
    });
    const { fetchImpl } = await renderTask(`${BASE}/activity`, routes);

    const story = await screen.findByRole("list", { name: "What happened" });
    const lines = within(story).getAllByRole("listitem").map((item) => item.textContent.replace(/^\d\d:\d\d:\d\d/, ""));
    expect(lines).toEqual([
      "Sent the prompt, 1 lineThe prompt of run-3",
      // These events are dated the day after the run began, and the story says so.
      "12 Nov",
      "Readforeman/builtins.py",
      "Rangit diff main",
      "Not run: this role may not use Bash",
      "The change does what the task asks.",
    ]);
    // No bookkeeping, no event names, no JSON, no decision word.
    expect(story).not.toHaveTextContent("{");
    expect(story).not.toHaveTextContent("APPROVE");
    expect(screen.getByText("what").tagName).toBe("STRONG");
    expect(screen.getByRole("heading", { name: "Review" }).closest(".section-heading")).toHaveTextContent("attempt 2");
    // Its row names the attempt after the step, as the heading does.
    const firstRow = within(screen.getByRole("table", { name: "Steps" })).getAllByRole("row")[1];
    expect(within(firstRow).getByText("attempt 2")).toHaveClass("activity-table__note");

    const facts = screen.getByRole("complementary", { name: "About this step" });
    expect(facts).not.toHaveTextContent("After");
    expect(facts).toHaveTextContent(/Reviewed\s*c248621/);
    expect(facts).toHaveTextContent(/By\s*Code reviewer/);
    expect(facts).toHaveTextContent(/Model\s*sonnet-5-5, set by the role/);
    expect(facts).toHaveTextContent(/May use\s*Read, Grep and Glob/);
    expect(facts).toHaveTextContent(/Next\s*Merge approval/);

    // The raw stream is read only to be downloaded, with everything else the run recorded.
    expect(calls(fetchImpl, "GET", `${outputUrl("run-3").slice(4)}?raw=true`)).toHaveLength(0);
    const saved = [];
    const created = vi.fn((blob) => {
      saved.push(blob);
      return "blob:transcript";
    });
    const revoked = vi.fn();
    vi.stubGlobal("URL", Object.assign(Object.create(URL), { createObjectURL: created, revokeObjectURL: revoked }));
    // jsdom cannot follow a download link; the click is where the browser saves the file.
    const clicked = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    try {
      fireEvent.click(within(facts).getByRole("button", { name: "Download the transcript" }));
      await waitFor(() => expect(saved).toHaveLength(1));
      expect(clicked).toHaveBeenCalledTimes(1);
      // The file's address is let go once the browser has it.
      await waitFor(() => expect(revoked).toHaveBeenCalledWith("blob:transcript"), { timeout: 2000 });
    } finally {
      vi.unstubAllGlobals();
      clicked.mockRestore();
    }
    const text = await new Promise((done) => {
      const reader = new FileReader();
      reader.onload = () => done(reader.result);
      reader.readAsText(saved[0]);
    });
    expect(text).toContain("The prompt of run-3");
    expect(text).toContain("engine.sprint_ready");
    expect(text).toContain('{"type":"result"}');

    // The step that answered a send-back names it, and picking it there shows it.
    const rows = within(screen.getByRole("table", { name: "Steps" })).getAllByRole("row").slice(1);
    fireEvent.click(within(rows[1]).getAllByRole("cell")[1]);
    const answered = await screen.findByRole("complementary", { name: "About this step" });
    await waitFor(() => expect(answered).toHaveTextContent(/After\s*Review, sent back/));
    fireEvent.click(within(answered).getByRole("button", { name: "Review, sent back" }));
    await waitFor(() => expect(rows[2]).toHaveClass("table__row--selected"));
  });

  const nineFiles = ["assay/serve.py", "tests/test_serve.py", "README.md", "assay/cli.py", "docs/a.md", "docs/b.md", "assay/__init__.py", "setup.cfg", "tests/conftest.py"].map(
    (path, index) => ({ path, added: 30 + index, removed: index, status: index === 1 ? "added" : "modified" }),
  );

  it("says a step's session and what it changed, in the Changes tab's words", async () => {
    const routes = taskRoutes({
      runs: [
        runItem("run-2", "develop", { role_id: "developer", outcome: "done", attempt: 2 }),
        runItem("run-1", "develop", { role_id: "developer", outcome: "done" }),
      ],
    });
    routes[outputUrl("run-2")] = outputPayload("run-2", "", {
      prompt: null,
      transcript: [{ at: on("11-11"), kind: "engine.step_changes", text: "", data: { from_sha: "c248621" } }],
      session: { continued_from: "run-1", continued_attempt: 1 },
      changes: {
        from_sha: "c248621ae45e",
        to_sha: "d0d0d0d",
        files: nineFiles,
        files_total: 9,
        added: 327,
        removed: 4,
        against: { kind: "attempt", sha: "c248621ae45e", run_id: "run-1", attempt: 1, branch: null },
      },
    });
    routes[outputUrl("run-1")] = outputPayload("run-1", "", {
      prompt: null,
      session: { continued_from: null, continued_attempt: null },
      changes: {
        from_sha: "0db4ca5aaaa",
        to_sha: "c248621ae45e",
        files: [{ path: "a.py", added: 1, removed: 0, status: "modified" }],
        files_total: 1,
        added: 1,
        removed: 0,
        against: { kind: "default_branch", sha: "0db4ca5aaaa", run_id: null, attempt: null, branch: "main" },
      },
    });
    routes[outputUrl("run-3")] = outputPayload("run-3", "", { prompt: null, session: null, changes: null, merge: null });
    await renderTask(`${BASE}/activity`, routes);

    const facts = await screen.findByRole("complementary", { name: "About this step" });
    expect(facts).toHaveTextContent(/Session\s*Continued from attempt 1/);
    expect(facts).toHaveTextContent(/Changed\s*9 files\s*\+327\s*−4/);
    expect(facts).toHaveTextContent("since attempt 1's commit c248621");
    // Five files, alphabetical, the new one marked, then the rest on request.
    const listed = () => Array.from(facts.querySelectorAll(".run-changes__file")).map((item) => item.textContent);
    expect(listed()).toEqual([
      "README.md+32 −2",
      "assay/__init__.py+36 −6",
      "assay/cli.py+33 −3",
      "assay/serve.py+30",
      "docs/a.md+34 −4",
    ]);
    expect(within(facts).queryByRole("link", { name: /serve/ })).toBeNull();
    fireEvent.click(within(facts).getByRole("button", { name: "Show all 9" }));
    expect(listed()).toHaveLength(9);
    expect(listed()).toContain("tests/test_serve.py added+31 −1");
    expect(within(facts).getByRole("button", { name: "Show fewer" })).toBeInTheDocument();

    // The attempt it continued is a link that picks that run.
    fireEvent.click(within(facts).getByRole("button", { name: "attempt 1" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Develop" }).closest(".section-heading")).not.toHaveTextContent("attempt 2"));
    const first = await screen.findByRole("complementary", { name: "About this step" });
    await waitFor(() => expect(first).toHaveTextContent(/Session\s*New/));
    expect(first).toHaveTextContent("since main at 0db4ca5, where the branch began");
    expect(first).toHaveTextContent(/Changed\s*1 file\s*\+1/);
    expect(first).not.toHaveTextContent("Show all");
  });

  it("shows no Changed row for a step that recorded none", async () => {
    const routes = taskRoutes({ runs: [runItem("run-1", "develop", { role_id: "developer", outcome: "done" })] });
    routes[outputUrl("run-1")] = outputPayload("run-1", "", { prompt: null, session: { continued_from: null, continued_attempt: null }, changes: null });
    await renderTask(`${BASE}/activity`, routes);
    const facts = await screen.findByRole("complementary", { name: "About this step" });
    await waitFor(() => expect(facts).toHaveTextContent(/Session\s*New/));
    expect(facts).not.toHaveTextContent("Changed");
    expect(facts).not.toHaveTextContent("Main before");
  });

  it("says what a merge brought in, and has no Branch row", async () => {
    const routes = taskRoutes({
      runs: [runItem("run-9", "merge", { role_id: "_builtin:merge", backend: "builtin", model: null, outcome: "success", cost_usd: 0, tokens: 0 })],
    });
    routes[outputUrl("run-9")] = outputPayload("run-9", "", {
      prompt: null,
      transcript: [{ at: on("11-11"), kind: "engine.merge", text: "", data: { branch: "feat/x", target: "main", sha: "c6aa057aaaa" } }],
      session: null,
      merge: {
        target_before: "0db4ca5bbbb",
        commits: [
          { sha: "c248621ae45e", subject: "feat: serve the dashboard from a single process" },
          { sha: "0a5b562ffff", subject: "fix: tests" },
        ],
        commits_total: 2,
        changes: { files: [], files_total: 9, added: 383, removed: 4 },
      },
    });
    await renderTask(`${BASE}/activity`, routes);

    const facts = await screen.findByRole("complementary", { name: "About this step" });
    expect(facts).toHaveTextContent(/Main before\s*0db4ca5/);
    expect(within(facts).getByText("0db4ca5")).toHaveAttribute("title", "0db4ca5bbbb");
    expect(facts).toHaveTextContent(/Merge commit\s*c6aa057/);
    expect(facts).toHaveTextContent(/Brought in\s*2 commits/);
    const commits = Array.from(facts.querySelectorAll(".run-changes__commit"));
    expect(commits.map((item) => item.textContent)).toEqual(["c248621feat: serve the dashboard from a single process", "0a5b562fix: tests"]);
    expect(commits[0]).toHaveAttribute("title", "feat: serve the dashboard from a single process");
    expect(facts).toHaveTextContent(/Changed\s*9 files\s*\+383\s*−4/);
    expect(within(facts).getByRole("link", { name: "9 files" })).toHaveAttribute("href", expect.stringMatching(/\/changes$/));
    expect(facts).not.toHaveTextContent("Branch");
    expect(facts).not.toHaveTextContent("Session");
  });

  it("says who decided a gate the project's setting decided, and that no one was asked", async () => {
    const routes = taskRoutes({
      runs: [runItem("run-5", "merge_approval", { role_id: "_builtin:human_gate", backend: "builtin", model: null, outcome: "approve", duration_ms: 10, cost_usd: 0, tokens: 0 })],
    });
    routes[outputUrl("run-5")] = outputPayload("run-5", "", {
      prompt: null,
      transcript: [
        { at: on("11-11"), kind: "workflow.step_started", text: "", data: { step: "merge_approval", visit_count: 1 } },
        { at: on("11-11"), kind: "workflow.gate_auto_approved", text: "", data: { policy: "merge_approval", step: "merge_approval" } },
        { at: on("11-11"), kind: "workflow.step_completed", text: "", data: { step: "merge_approval", outcome: "approve" } },
        { at: on("11-11"), kind: "workflow.transition", text: "", data: { to_step: "merge" } },
      ],
    });
    await renderTask(`${BASE}/activity`, routes);
    const story = await screen.findByRole("list", { name: "What happened" });
    expect(within(story).getAllByRole("listitem").map((item) => item.textContent.replace(/^\d\d:\d\d:\d\d/, ""))).toEqual([
      "Approved without asking anyone",
    ]);
    const facts = screen.getByRole("complementary", { name: "About this step" });
    expect(within(facts).getByText("Approved by setting")).toHaveClass("tone-idle");
    // Its row says the same, in no colour: no one looked.
    const row = within(screen.getByRole("table", { name: "Steps" })).getAllByRole("row")[1];
    expect(within(row).getByText("Approved by setting")).toHaveClass("tone-idle");
    // In the words of the task's Details. The fixture's setting is now "a user", so its source is not claimed.
    expect(facts).toHaveTextContent(/Decided by\s*Foreman approves merges/);
    expect(facts).toHaveTextContent(/Next\s*Merge/);
    expect(facts).not.toHaveTextContent("Took");
    expect(facts).not.toHaveTextContent("Spend");
  });

  it("says when nothing has run", async () => {
    await renderTask(`${BASE}/activity`, taskRoutes({ runs: [] }));
    expect(await screen.findByText("Nothing has run on this task yet.")).toBeInTheDocument();
  });
});

describe("the page keeps its parts apart", () => {
  it("gives every decision one shape: the question, then its facts on the line below", () => {
    const css = readFileSync(resolve(process.cwd(), "src/styles/task.css"), "utf8");
    const body = css.match(/\.decision__body\s*\{([^}]*)\}/)[1];
    expect(body).toMatch(/flex-direction: column;/);
    expect(body).not.toMatch(/flex-wrap/);
  });

  it.each([
    ["at a gate", {}],
    ["in the backlog", { status: "todo", in_backlog: true, blocked_kind: null, awaiting_human_gate: false }],
    [
      "with a question",
      {
        blocked_kind: "question",
        awaiting_human_gate: false,
        gate_policy: null,
        question: { question: "Which store?", options: ["SQLite", "A file"], recommendation: { option: 1, why: "It is there." }, step: "develop" },
      },
    ],
  ])("stands a decision %s between two lines, right over the tabs", async (_kind, task) => {
    await renderTask(BASE, taskRoutes({ task: taskDetail(task) }));
    const section = (await screen.findByRole("heading", { level: 2, name: /\?$/ })).closest("section");
    // One class for every kind, and the tabs, which have no line over them, come next: neither line is missing or doubled.
    expect(section).toHaveClass("decision");
    expect(section.nextElementSibling).toHaveClass("tabs");
    const css = readFileSync(resolve(process.cwd(), "src/styles/task.css"), "utf8");
    expect(css.match(/\n\.decision\s*\{([^}]*)\}/)[1]).toMatch(/border-block: var\(--line-width\) solid var\(--color-line-frame\);/);
    expect(css.match(/\n\.decision--question\s*\{([^}]*)\}/)[1]).not.toContain("border");
  });

  it("reads checks and changes once on load", async () => {
    const { fetchImpl } = await renderTask();
    await screen.findByRole("region", { name: "Approve the merge into main?" });
    expect(calls(fetchImpl, "GET", CHECKS_URL.slice(4))).toHaveLength(1);
    expect(calls(fetchImpl, "GET", CHANGES_URL.slice(4))).toHaveLength(1);
  });
});

describe("details beyond the usual", () => {
  it("names what the task waits for and a priority that was set", async () => {
    const task = taskDetail({
      priority: 2,
      dependencies: [
        { id: "task-a", task_key: "FOR-11", title: "Record the result line", status: "done" },
        { id: "task-b", task_key: "FOR-12", title: "Time the test step", status: "todo" },
        { id: "task-gone", task_key: null, title: null, status: null },
      ],
    });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await detailsColumn();
    expect(within(details).getByRole("link", { name: /FOR-11 Record the result line/ })).toHaveAttribute("href", "/dashboard/tasks/task-a");
    expect(details).toHaveTextContent(/FOR-11 done\s*Record the result line/);
    expect(details).toHaveTextContent(/FOR-12 queued\s*Time the test step/);
    expect(details).toHaveTextContent("A task that no longer exists");
    expect(details).toHaveTextContent(/Priority\s*2/);
  });

  it("says that a task waits for the engine's restart onto new code, and after which tasks", async () => {
    const start_wait = {
      reason: "new_code", waits_for: ["FOR-12"], waits_for_ids: ["t12"], paths: [], since: "2026-12-23T18:26:00Z",
      words: "the engine starts nothing more until FOR-12 ends and it restarts onto new code",
    };
    const task = taskDetail({ status: "todo", blocked_kind: null, awaiting_human_gate: false, workflow_current_step: null, start_wait });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await screen.findByRole("region", { name: "Task" });
    expect(details).toHaveTextContent("Waiting for engine restart");
    expect(details).toHaveTextContent("The engine starts nothing more until FOR-12 ends and it restarts onto new code.");
  });

  it("says in its Status which resource its step waits for, who holds it and since when", async () => {
    const asked = new Date();
    asked.setHours(14, 6, 0, 0);
    const waits_for_resources = {
      step: "test", asked_at: asked.toISOString(), needs: ["staging"], words: "staging (held by FOR-258)",
      waits_for: [{ name: "Staging environment", place: "server", held_by: ["FOR-258"], cap: null }],
    };
    const task = taskDetail({ status: "in_progress", blocked_kind: null, awaiting_human_gate: false, workflow_current_step: "test", step_running: false, waits_for_resources });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await screen.findByRole("region", { name: "Task" });
    const status = within(details).getByText("Status").closest(".details-list__row");
    expect(status).toHaveTextContent("Waiting Test");
    expect(within(status).getByText("After FOR-258, which has Staging environment, since 14:06")).toBeInTheDocument();
  });

  it("says what a finished task's kept working copy holds", async () => {
    const path = "/srv/foreman/.foreman/worktrees/FOR-14";
    const task = taskDetail({ worktree_path: path, worktree_kept: { path, holds: "1 commit on no branch (abc1234 feat: x)" } });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await detailsColumn();
    expect(details).toHaveTextContent(path);
    expect(details).toHaveTextContent("It holds 1 commit on no branch (abc1234 feat: x).");
  });

  it("shows every detail at once, leaving out rows with nothing to say", async () => {
    const task = taskDetail({
      worktree_path: "/srv/foreman/.foreman/worktrees/FOR-14",
      step_visit_counts: { develop: 2, test: 1 },
      totals: { run_count: 4, total_cost_usd: 0.72, token_usage: { input: 1200, output: 34000, cache_read: 2500000 } },
    });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await detailsColumn();
    expect(details).not.toHaveTextContent("Depends on");
    expect(details).not.toHaveTextContent("Priority");
    // Nothing behind a control: the working copy and tokens are there at once.
    expect(within(details).queryByRole("button", { name: "More details" })).toBeNull();
    expect(details).toHaveTextContent("/srv/foreman/.foreman/worktrees/FOR-14");
    expect(details).not.toHaveTextContent("Copy kept");
    expect(details).toHaveTextContent("1.2K in, 34K out, 2.5M cached");
    // How often each step ran is the rows of the Steps table, not a detail.
    expect(details).not.toHaveTextContent("Times at each step");
    expect(details).not.toHaveTextContent("Develop 2, Test 1");
  });
});

describe("The agent's side bar", () => {
  const working = () => [runItem("run-9", "develop", { status: "running", outcome: null, finished_at: null })];
  const IN_PROGRESS = { status: "in_progress", blocked_kind: null };
  const button = () => within(screen.getByRole("banner")).getByRole("button", { name: "Agent" });
  const bar = () => screen.findByRole("complementary", { name: "Agent" });
  const noBar = () => expect(screen.queryByRole("complementary", { name: "Agent" })).toBeNull();

  beforeEach(() => window.localStorage.clear());

  async function open(runs, task = IN_PROGRESS, path = BASE) {
    const routes = taskRoutes({ task: taskDetail(task), runs });
    routes[outputUrl("run-9")] = outputPayload("run-9", "Reading the parser.");
    const utils = await renderTask(path, routes);
    // Closed until the user opens it (owner, 2026-11-24).
    noBar();
    fireEvent.click(button());
    return { ...utils, panel: await bar() };
  }

  it("has the manager's place on a task page, closed until asked for when nothing runs", async () => {
    await renderTask();
    expect(within(screen.getByRole("banner")).queryByRole("button", { name: "Manager" })).toBeNull();
    expect(button()).toHaveAttribute("aria-pressed", "false");
    noBar();

    fireEvent.click(button());
    const panel = await bar();
    expect(within(panel).getByRole("heading", { name: "Agent" })).toBeInTheDocument();
    // Oldest first, and the last step an agent or the engine did is open.
    const steps = await within(panel).findAllByRole("button", { expanded: false });
    expect(steps.map((step) => step.textContent)).toEqual([expect.stringMatching(/^Test/)]);
    expect(within(panel).getByRole("button", { expanded: true })).toHaveTextContent(/^ReviewApprove/);
    expect(await within(panel).findByText("Reviewed the change.")).toBeInTheDocument();
    expect(within(panel).queryByText("Ran 1221 tests")).toBeNull();

    // Any step opens and closes.
    fireEvent.click(steps[0]);
    expect(await within(panel).findByText("Ran 1221 tests")).toBeInTheDocument();
    fireEvent.click(button());
    noBar();
  });

  it("writes a step's spend in figures of one width after its other facts, and nothing for no spend", async () => {
    const { panel } = await open([
      runItem("run-9", "develop", { cost_usd: 0.09, duration_ms: 7000 }),
      runItem("run-8", "test", { cost_usd: 0, duration_ms: 7000 }),
    ]);
    const facts = [...panel.querySelectorAll(".agent__step-facts")];
    const spend = within(facts[1]).getByText("$0.09");
    expect(spend).toHaveClass("figures");
    expect(facts[1].lastElementChild).toBe(spend);
    expect(facts[0].textContent).not.toContain("$");
  });

  it("is closed while a step is in progress until the user opens it, then on what that step is doing", async () => {
    const routes = taskRoutes({ task: taskDetail(IN_PROGRESS), runs: working() });
    // The step's own line says how it started; a user's words have their own place.
    routes[outputUrl("run-9")] = outputPayload("run-9", "Reading the parser.", {
      transcript: [
        { at: "2026-11-11T08:00:00Z", kind: "workflow.step_started", text: "", data: { step: "develop" } },
        { at: "2026-11-11T08:00:01Z", kind: "agent.started", text: "", data: { command: "claude --print" } },
        { at: "2026-11-11T08:00:02Z", kind: "human.message", text: "", data: { text: "Mind the cache." } },
        { at: "2026-11-11T08:00:03Z", kind: "agent.message", text: "", data: { phase: "assistant", text: "Reading the parser." } },
      ],
    });
    await renderTask(BASE, routes);
    // Nothing opens it on its own, not even a step at work.
    expect(button()).toHaveAttribute("aria-pressed", "false");
    noBar();
    fireEvent.click(button());
    const panel = await bar();
    expect(panel).toHaveTextContent("Develop is running");
    expect(await within(panel).findByText("Reading the parser.")).toBeInTheDocument();
    const story = within(panel).getByRole("list", { name: "What develop did" });
    expect(within(story).getAllByRole("listitem")).toHaveLength(1);
    expect(button()).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(button());
    noBar();
  });

  it("stays as the user left it, on every task and on the next visit, apart from the manager's", async () => {
    const view = await renderTask();
    noBar();
    fireEvent.click(button());
    await bar();
    expect(window.localStorage.getItem("foreman.dashboard.agent.open")).toBe("true");
    // The manager's side bar is remembered on its own.
    expect(window.localStorage.getItem("foreman.dashboard.manager.open")).toBeNull();
    view.unmount();

    // Opened, it is open on the next visit.
    const again = await renderTask();
    expect(await bar()).toBeInTheDocument();
    fireEvent.click(button());
    noBar();
    expect(window.localStorage.getItem("foreman.dashboard.agent.open")).toBe("false");
    again.unmount();

    // Closed, it stays closed, even on a task with a step at work.
    await renderTask(BASE, taskRoutes({ task: taskDetail(IN_PROGRESS), runs: working() }));
    expect(button()).toHaveAttribute("aria-pressed", "false");
    noBar();
  });

  it("reads a running step again as it prints", async () => {
    const { fetchImpl, panel } = await open(working());
    await within(panel).findByText("Reading the parser.");
    const reads = () => calls(fetchImpl, "GET", "/api/v1/runs/run-9/output").length;
    const before = reads();
    fetchImpl.routes[outputUrl("run-9")] = outputPayload("run-9", "Editing the parser.");
    const source = fetchImpl.EventSource.sources.find((entry) => entry.url === "/api/v1/projects/foreman/stream");
    source.emit({ type: "event", event: { id: "e1", event_type: "agent.message", task_id: "another-task" } });
    source.emit({ type: "event", event: { id: "e2", event_type: "agent.message", task_id: TASK_ID } });
    source.emit({ type: "event", event: { id: "e3", event_type: "agent.command", task_id: TASK_ID } });
    expect(await within(panel).findByText("Editing the parser.", {}, { timeout: 3000 })).toBeInTheDocument();
    expect(reads()).toBe(before + 1);
  });

  it("queues a note safely for the next step without offering an interrupt submit", async () => {
    const { panel } = await open(working());
    const box = within(panel).getByRole("form", { name: "Tell the agent" });
    expect(within(box).getByLabelText("Tell the agent (Develop is running)")).toBeInTheDocument();
    expect(within(box).queryByRole("button", { name: "Interrupt and tell it now" })).toBeNull();
    expect(within(box).getByRole("button", { name: "Save for next step" })).toBeInTheDocument();
    // It is the only such box on the page, on every tab.
    expect(screen.getAllByRole("form", { name: "Tell the agent" })).toHaveLength(1);
  });

  it("is the only box for it on the Activity tab too", async () => {
    await open(working(), IN_PROGRESS, `${BASE}/activity`);
    await screen.findByRole("table", { name: "Steps" });
    expect(screen.getAllByRole("form", { name: "Tell the agent" })).toHaveLength(1);
    expect(screen.queryByRole("list", { name: "Told the agent" })).toBeNull();
  });

  it("with no step in progress, a note can only be saved for the next one", async () => {
    const { fetchImpl, panel } = await open([runItem("run-9", "develop")]);
    fetchImpl.routes[post("messages")] = { status: "recorded", message: "Recorded. The next agent step for this task will read it." };
    const box = within(panel).getByRole("form", { name: "Tell the agent" });
    expect(within(box).queryByRole("button", { name: "Interrupt and tell it now" })).toBeNull();
    fireEvent.click(within(box).getByRole("button", { name: "Save for next step" }));
    expect(await within(box).findByRole("alert")).toHaveTextContent("Write what to tell it first.");
    fireEvent.change(within(box).getByRole("textbox", { name: "Tell the agent" }), { target: { value: "Count skipped tests." } });
    fireEvent.click(within(box).getByRole("button", { name: "Save for next step" }));
    expect(await screen.findByRole("status")).toHaveTextContent("The next agent step for this task will read it.");
    expect(calls(fetchImpl, "POST", `/api/v1/tasks/${TASK_ID}/messages`)[0].body).toEqual({ text: "Count skipped tests." });
  });

  it("takes a note before any agent has worked on the task", async () => {
    await renderTask(BASE, taskRoutes({ task: taskDetail({ status: "todo", blocked_kind: null }), runs: [] }));
    fireEvent.click(button());
    const panel = await bar();
    expect(await within(panel).findByText("No agent has worked on this task yet.")).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Save for next step" })).toBeInTheDocument();
  });

  it("leaves out the runs that only record that the task was filed or planned", async () => {
    const runs = [runItem("run-9", "develop"), runItem("run-file", "file", { backend: "engine", outcome: "file" })];
    const { panel } = await open(runs);
    const thread = within(panel).getByRole("list", { name: "Steps and what was said" });
    expect(Array.from(thread.children).map((item) => item.textContent)).toEqual([expect.stringMatching(/^DevelopDone/)]);
  });

  it("shows a finished task's steps and takes no more notes", async () => {
    const routes = taskRoutes({ task: taskDetail({ status: "done", blocked_kind: null }), runs: [runItem("run-9", "develop")] });
    routes[outputUrl("run-9")] = outputPayload("run-9", "Done.");
    await renderTask(BASE, routes);
    fireEvent.click(button());
    const panel = await bar();
    expect(await within(panel).findByText("Done.")).toBeInTheDocument();
    expect(within(panel).queryByRole("form", { name: "Tell the agent" })).toBeNull();
  });

  it("shows what a user said where it was said, and whether it was read", async () => {
    const { panel } = await open(
      [
        runItem("run-9", "develop", { status: "running", outcome: null, finished_at: null, started_at: "2026-11-11T08:00:00Z" }),
        runItem("run-8", "develop", { outcome: "error", started_at: "2026-11-10T09:30:00Z" }),
      ],
      {
        ...IN_PROGRESS,
        guidance: [
          { event_id: "e1", text: "Earlier advice.", recorded_at: "2026-11-10T09:00:00Z", delivered: true, delivered_at: "2026-11-10T10:00:00Z", delivered_role: "developer", delivered_step: "develop" },
          { event_id: "e2", text: "Newer advice.", recorded_at: "2026-11-11T09:00:00Z", delivered: false, delivered_at: null, delivered_role: null, delivered_step: null },
        ],
      },
    );
    const thread = within(panel).getByRole("list", { name: "Steps and what was said" });
    const order = Array.from(thread.children).map((item) => item.textContent);
    expect(order).toHaveLength(4);
    expect(order[0]).toMatch(/Earlier advice\..*Read by the agent at develop, 10 Nov/);
    expect(order[1]).toMatch(/^DevelopFailed/);
    expect(order[2]).toMatch(/^DevelopRunning/);
    expect(order[3]).toMatch(/Newer advice\..*Waiting for the developer's next step/);
  });

  it("saves the note for the next step without interrupting while running", async () => {
    const { fetchImpl, panel } = await open(working());
    fetchImpl.routes[post("messages")] = { status: "recorded", message: "Recorded. The next agent step for this task will read it." };
    const box = within(panel).getByRole("form", { name: "Tell the agent" });
    fireEvent.change(within(box).getByRole("textbox"), { target: { value: " Later is fine. " } });
    fireEvent.click(within(box).getByRole("button", { name: "Save for next step" }));

    await waitFor(() => expect(calls(fetchImpl, "POST", `/api/v1/tasks/${TASK_ID}/messages`)).toHaveLength(1));
    expect(calls(fetchImpl, "POST", `/api/v1/tasks/${TASK_ID}/messages`)[0].body).toEqual({ text: "Later is fine." });
    expect(calls(fetchImpl, "POST", `/api/v1/tasks/${TASK_ID}/steer`)).toHaveLength(0);
    expect(await screen.findByRole("status")).toHaveTextContent("The next agent step for this task will read it.");
    expect(within(box).getByRole("textbox")).toHaveValue("");
  });

  it("asks for words first and shows API refusal when saving guidance fails", async () => {
    const { fetchImpl, panel } = await open(working());
    fetchImpl.routes[post("messages")] = reply(400, { error: "Task cannot accept guidance.", code: "validation_error" });
    const box = within(panel).getByRole("form", { name: "Tell the agent" });
    fireEvent.click(within(box).getByRole("button", { name: "Save for next step" }));
    expect(await within(box).findByRole("alert")).toHaveTextContent("Write what to tell it first.");
    fireEvent.change(within(box).getByRole("textbox"), { target: { value: "Stop." } });
    expect(within(box).queryByRole("alert")).toBeNull();
    fireEvent.click(within(box).getByRole("button", { name: "Save for next step" }));
    expect(await within(box).findByRole("alert")).toHaveTextContent("Task cannot accept guidance.");
  });

  it("uses Activity vocabulary, role names, and inline developer reports inside open steps", async () => {
    const devRecord = {
      kind: "developer_report",
      fields: {
        summary: "Updated parser.",
        criteria: [{ criterion: "Handles empty lines", verification: "Ran `vitest`", verified: true }],
      },
    };
    const runs = [
      runItem("run-9", "develop", {
        started_at: on("11-12"),
        finished_at: on("11-12"),
        status: "completed",
        outcome: "done",
        commit_sha: COMMIT,
        record: devRecord,
      }),
      runItem("run-8", "test", {
        role_id: "_builtin:run_tests",
        backend: "builtin",
        model: null,
        status: "completed",
        outcome: "success",
        tests: { tests: 42, passed: 42, failed: 0, skipped: 0 },
      }),
    ];
    const { panel } = await open(runs, { status: "in_progress", blocked_kind: null });
    const testHead = within(panel).getByRole("button", { name: /^Test/ });
    expect(testHead).toHaveTextContent("42 passed");
    expect(testHead).toHaveTextContent("Foreman");
    const devHead = within(panel).getByRole("button", { name: /^Develop/ });
    expect(devHead).toHaveTextContent("Committed");
    expect(devHead).toHaveTextContent("Developer");
    const report = await within(panel).findByRole("region", { name: "Developer's report" });
    expect(report).toHaveTextContent("Updated parser.");
    expect(report).toHaveTextContent("Handles empty lines");
  });
});

describe("task Overview findings", () => {
  it("lists findings fixed by the task and findings reported while it ran", async () => {
    const task = taskDetail({
      findings: [
        {
          id: "f-fix",
          finding_key: "FOR-F10",
          title: "Parser panics on empty input",
          severity: "S1",
          state: "being_fixed",
          state_words: "being fixed",
        },
      ],
      reported_findings: [
        {
          id: "f-rep",
          finding_key: "FOR-F11",
          title: "Side effect in logging helper",
          severity: "S3",
          state: "open",
          state_words: "open",
          source: "agent",
          sightings: 0,
        },
      ],
    });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await detailsColumn();
    const fixedLink = within(details).getByRole("link", { name: /FOR-F10 Parser panics on empty input/ });
    expect(fixedLink).toHaveAttribute("href", "/dashboard/projects/foreman/findings?finding=FOR-F10");
    const fixes = within(details).getByRole("region", { name: /^Fixes findings/ });
    expect(fixes).toContainElement(fixedLink);
    expect(fixes).toHaveTextContent("S1, being fixed");
    // A long title shows two lines, and opens.
    const title = within(fixes).getByText("Parser panics on empty input").closest(".long-text__text");
    expect(title.style.getPropertyValue("--long-text-lines")).toBe("2");

    expect(within(details).queryByText("Resources made")).toBeNull();
    const repLink = within(details).getByRole("link", { name: /FOR-F11 Side effect in logging helper/ });
    expect(repLink).toHaveAttribute("href", "/dashboard/projects/foreman/findings?finding=FOR-F11");
    const reported = within(details).getByRole("region", { name: /^Findings reported/ });
    expect(reported).toContainElement(repLink);
    expect(reported).toHaveTextContent("S3, open");
  });
});

describe("the resources a task made", () => {
  it("lists those still recorded once it is finished, with how to remove each", async () => {
    const made = (name, fields) => ({
      id: `r-${name}`, name, place: "project", worker_name: null, remove_how: null, remove_how_words: "not recorded",
      in_project: true, another_project: false, ...fields,
    }); // prettier-ignore
    const task = taskDetail({
      status: "done",
      resources_made: [
        made("bucket", { remove_how: "aws s3 rb s3://b\nAsk Ana", remove_how_words: "aws s3 rb s3://b\nAsk Ana" }),
        made("spare", { place: "server", in_project: false }),
        made(null, { id: null, in_project: false, another_project: true }),
      ],
    });
    await renderTask(BASE, taskRoutes({ task }));
    const details = await detailsColumn();
    const row = within(details).getByRole("region", { name: /^Resources made/ });
    const items = within(row).getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "bucket This projectTo remove it: aws s3 rb s3://b\nAsk Ana",
      "spare ServerTo remove it: not recorded",
      "A resource of another project ",
    ]);
    expect(within(row).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
      "/dashboard/machines/resources/bucket?project=foreman",
    ]);
  });
});
