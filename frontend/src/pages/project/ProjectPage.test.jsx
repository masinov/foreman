import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { publishProjectEvent } from "../../app/projectEvents";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import {
  ACTIVE,
  ACTIVE_TASKS,
  ACTIVE_TASKS_URL,
  activityUrl,
  BRANCH_URL,
  finishedUrl,
  FINISHED,
  FINISHED_SHOWN_URL,
  PLANNED,
  PROJECT_NEEDS_YOU_URL,
  projectRoutes,
  QUEUE_URL,
  sprint,
  sprintTask,
} from "../../testing/projectFixture";
import { activityPage, counts, happened, MERGE_ITEM, on, ORDER_ITEM, stepRan, UNBLOCK_ITEM, work, workspacePayload } from "../../testing/workspaceFixture";


function withWork(routes, state, fields = {}) {
  const payload = workspacePayload();
  payload.projects[0].work = work(state, fields);
  routes["GET /api/v1/workspace"] = payload;
  return routes;
}

/** The top bar, where the page has its work's status and controls. */
const topBar = () => screen.getByRole("banner");

/** An item of the page's More. */
function pick(name) {
  fireEvent.click(within(topBar()).getByRole("button", { name: "More" }));
  return screen.getByRole("menuitem", { name });
}

function calls(fetchImpl, method, url) {
  return fetchImpl.calls.filter((call) => call.method === method && call.url === url);
}

async function renderProject(path = "/dashboard/projects/foreman", routes = projectRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp(path, fetchImpl);
  await screen.findByRole("heading", { level: 1, name: "Sprints" });
  return { ...utils, fetchImpl };
}

async function renderActivity(routes = projectRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp("/dashboard/projects/foreman/activity", fetchImpl);
  await screen.findByRole("heading", { level: 1, name: "Activity" });
  return { ...utils, fetchImpl };
}

/** The Needs you of the page, and the item in it that says `text`. */
const needsYouRegion = () => screen.getByRole("region", { name: /Needs you/ });
const cardOf = async (text) => (await within(needsYouRegion()).findByText(text)).closest("li");

/** The page itself: the bar names the same sprints and tasks. */
const main = () => within(screen.getByRole("main"));

describe("the project's page", () => {
  it("has its work in the top bar and what needs the person, and no way to other pages", async () => {
    await renderProject();
    // The state is a word; which task and step are its detail (ADR-0043).
    const state = await within(topBar()).findByRole("button", { name: "Working" });
    expect(state).toHaveAttribute("title", "FOR-13 Develop");
    expect(topBar().querySelector(".status--running")).not.toBeNull();

    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    expect(await within(needsYou).findByText("FOR-14")).toBeInTheDocument();
    // One project: it is not named.
    expect(within(needsYou).queryByText("Foreman")).toBeNull();

    // Backlog, Activity and Settings are in the bar, not tabs or buttons here.
    const main = within(screen.getByRole("main"));
    expect(main.queryByRole("navigation")).toBeNull();
    for (const name of [/^Backlog/, /settings/i, "Activity"]) expect(main.queryByRole("link", { name })).toBeNull();
    await waitFor(() => expect(document.title).toBe("Foreman, Sprints · Foreman"));
  });

  it("says when there is no such project", async () => {
    renderApp("/dashboard/projects/nope", createFakeFetch(projectRoutes()));
    expect(await screen.findByRole("heading", { name: "There is no project nope" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to the workspace" })).toHaveAttribute("href", "/dashboard");
  });
});

describe("the project's work", () => {
  it("offers Pause, and Stop under More, while a step runs, and sends them for the active sprint", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/sprints/sprint-56/pause"] = { task_ids: ["task-x"], task_keys: ["FOR-13", "FOR-14"] };
    routes["POST /api/v1/sprints/sprint-56/stop"] = { task_ids: ["task-x"], task_keys: ["FOR-13"] };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = topBar();
    // Nothing is paused: no Resume, and no Start worker while one runs.
    expect(within(row).queryByRole("button", { name: "Resume" })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Start worker" })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Stop" })).toBeNull();

    fireEvent.click(within(row).getByRole("button", { name: "Pause" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Paused FOR-13 and FOR-14.");
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/pause")).toHaveLength(1);
    // The head reloads to show what the work does next.
    await waitFor(() => expect(calls(fetchImpl, "GET", "/api/v1/workspace").length).toBeGreaterThanOrEqual(2));

    fireEvent.click(pick("Stop"));
    expect(await screen.findByText("Stopped FOR-13.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/stop")).toHaveLength(1);
  });

  it("says the work is paused, with who and when on a tap, and offers Resume", async () => {
    const routes = withWork(projectRoutes(), "paused", {
      paused: 3, unfinished: 3, by: "ana", at: "2026-11-02T14:02:00Z",
    });
    routes["POST /api/v1/sprints/sprint-56/resume"] = { task_keys: ["FOR-13", "FOR-14", "FOR-15", "FOR-16"] };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = topBar();
    const line = within(row).getByRole("button", { name: "Paused" });
    expect(line).toHaveAttribute("title", "Paused by ana since 2 Nov");
    fireEvent.click(line);
    expect(within(row).getByText("Paused by ana since 2 Nov")).toBeInTheDocument();
    // Everything is paused: nothing to pause, nothing running to stop.
    expect(within(row).queryByRole("button", { name: "Pause" })).toBeNull();
    fireEvent.click(within(row).getByRole("button", { name: "More" }));
    expect(screen.queryByRole("menuitem", { name: "Stop" })).toBeNull();
    fireEvent.click(within(row).getByRole("button", { name: "Resume" }));
    expect(await screen.findByText("Resumed FOR-13, FOR-14, FOR-15 and 1 more.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/resume")).toHaveLength(1);
  });

  it("offers only Unblock for a blocked sprint, its reason on hover", async () => {
    const routes = withWork(projectRoutes(), "blocked", {
      scope: "sprint", reason: "waiting for the design", by: "ana", at: "2026-11-02T14:02:00Z", unfinished: 3,
    });
    routes["POST /api/v1/sprints/sprint-56/unblock"] = { unblocked: { reason: "waiting for the design" } };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = topBar();
    expect(within(row).getByRole("button", { name: "Blocked" })).toHaveAttribute(
      "title",
      "Blocked by ana since 2 Nov: waiting for the design",
    );
    for (const name of ["Pause", "Resume", "More"]) expect(within(row).queryByRole("button", { name })).toBeNull();
    fireEvent.click(within(row).getByRole("button", { name: "Unblock" }));
    expect(await screen.findByText("Unblocked Sprint 56: engine truthfulness.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/unblock")).toHaveLength(1);
  });

  it("says when no worker runs the project, and starts one", async () => {
    const routes = withWork(projectRoutes(), "waiting", { unfinished: 2, no_worker: true });
    routes["POST /api/v1/projects/foreman/agent/start"] = reply(400, {
      error: "Could not start a resident engine for foreman: no space left.",
      code: "action_failed",
    });
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = topBar();
    expect(within(row).getByRole("button", { name: "No worker" })).toHaveAttribute("title", "Waiting. No worker runs this project.");
    fireEvent.click(within(row).getByRole("button", { name: "Start worker" }));
    expect(await main().findByRole("alert")).toHaveTextContent("Could not start a resident engine for foreman: no space left.");
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/agent/start").map((call) => call.body)).toEqual([{}]);
  });

  it("says which steps wait for a spent usage window, and lifts the wait on Try again", async () => {
    const routes = withWork(projectRoutes(), "waiting", { unfinished: 2 });
    routes["GET /api/v1/workspace"].projects[0].usage_waits = [
      {
        backend: "codex",
        until: on("03-04"),
        retry_after: null,
        detail: "You've hit your usage limit.",
        steps: [
          { task_id: "task-13", task_key: "FOR-13", title: "Thirteen", step: "develop", backend: "codex" },
          { task_id: "task-14", task_key: "FOR-14", title: "Fourteen", step: "code_review", backend: "codex" },
        ],
      },
    ];
    routes["POST /api/v1/projects/foreman/engine/commands"] = () => {
      // The worker lifts the wait: the next read has none.
      const payload = withWork({}, "waiting", { unfinished: 2 })["GET /api/v1/workspace"];
      payload.projects[0].usage_waits = [];
      routes["GET /api/v1/workspace"] = payload;
      return { project_id: "foreman", resident: true, requested_by: "ana", command: { id: "c-1", command: "retry", status: "pending", backend: "codex" } };
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const waits = main().getByRole("list", { name: "Usage limits" });
    expect(waits).toHaveTextContent("Codex usage limit until");
    expect(waits).toHaveTextContent("Waiting: FOR-13 Develop, FOR-14 Code review");
    fireEvent.click(within(waits).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Asked the worker to try Codex again.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/engine/commands").map((call) => call.body)).toEqual([
      { command: "retry", backend: "codex" },
    ]);
    await waitFor(() => expect(main().queryByRole("list", { name: "Usage limits" })).toBeNull());
  });

  it("says which stored role keeps the project from running, and where it is corrected", async () => {
    const message = "Nothing runs for this project until role 'developer' can be used again. {task_title!r} cannot be filled.";
    const routes = withWork(projectRoutes(), "unusable_definitions", {
      unfinished: 2,
      unusable: { message, definitions: [{ kind: "role", id: "developer", reason: "{task_title!r} cannot be filled." }] },
    });
    await renderProject("/dashboard/projects/foreman", routes);
    const row = topBar();
    expect(within(row).getByRole("button", { name: "Held" })).toHaveAttribute("title", message);
    expect(main().getByText((text) => text.includes(message))).toBeInTheDocument();
    expect(main().getByRole("link", { name: "Open the roles" })).toHaveAttribute(
      "href",
      "/dashboard/projects/foreman/settings/roles",
    );
  });

  it("says Not started with no controls when no sprint is active", async () => {
    const routes = projectRoutes();
    const payload = workspacePayload();
    payload.projects[0].active_sprint = null;
    payload.projects[0].work = work("not_started");
    routes["GET /api/v1/workspace"] = payload;
    await renderProject("/dashboard/projects/foreman", routes);
    const row = topBar();
    expect(within(row).getByText("Not started")).toBeInTheDocument();
    for (const name of ["Pause", "Resume", "Unblock", "More"]) expect(within(row).queryByRole("button", { name })).toBeNull();
  });

  it("shows a refused pause's sentence over the page", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/sprints/sprint-56/pause"] = reply(400, {
      error: "Nothing in sprint 'Sprint 56' can be paused.",
      code: "invalid_request",
    });
    await renderProject("/dashboard/projects/foreman", routes);
    fireEvent.click(within(topBar()).getByRole("button", { name: "Pause" }));
    expect(await main().findByRole("alert")).toHaveTextContent("Nothing in sprint 'Sprint 56' can be paused.");
  });
});

describe("Needs you on the project page", () => {
  it("caps at five with Show all, which loads the rest from the server", async () => {
    const items = Array.from({ length: 8 }, (_, index) => ({
      ...UNBLOCK_ITEM,
      task_id: `t${index}`,
      task_key: `FOR-${200 + index}`,
    }));
    const routes = projectRoutes();
    routes[PROJECT_NEEDS_YOU_URL] = { items: items.slice(0, 5), total: 8 };
    routes["GET /api/v1/projects/foreman/needs-you?limit=3&offset=5"] = { items: items.slice(5), total: 8 };
    await renderProject("/dashboard/projects/foreman", routes);
    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    expect(await within(needsYou).findByText("FOR-204")).toBeInTheDocument();
    expect(within(needsYou).getByRole("heading", { name: /Needs you\s*8/ })).toBeInTheDocument();
    expect(within(needsYou).queryByText("FOR-205")).toBeNull();
    fireEvent.click(within(needsYou).getByRole("button", { name: "Show all 8" }));
    expect(await within(needsYou).findByText("FOR-207")).toBeInTheDocument();
  });

  it("lists a blocked sprint with its reason, and unblocks it from its row", async () => {
    const routes = projectRoutes();
    routes[PROJECT_NEEDS_YOU_URL] = {
      items: [
        {
          kind: "unblock_sprint",
          project_id: "foreman",
          project_name: "Foreman",
          sprint_id: "sprint-56",
          sprint_title: "Sprint 56: engine truthfulness",
          task_id: null,
          task_key: null,
          task_title: null,
          since: on("11-10"),
          blocked: { reason: "waiting for the design", by: "ana" },
        },
      ],
      total: 1,
    };
    routes["POST /api/v1/sprints/sprint-56/unblock"] = { unblocked: { reason: "waiting for the design" } };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = await cardOf("Blocked sprint");
    expect(row).toHaveTextContent("waiting for the design");
    expect(within(row).getByRole("link", { name: "Sprint 56: engine truthfulness" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    fireEvent.click(within(row).getByRole("button", { name: "Unblock Sprint 56: engine truthfulness" }));
    expect(await screen.findByText("Unblocked Sprint 56: engine truthfulness.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/unblock")).toHaveLength(1);
  });

  it("unblocks a blocked task from its row, and says a refusal", async () => {
    const routes = projectRoutes();
    let refuse = true;
    routes["POST /api/v1/tasks/task-stuck/unblock"] = () => {
      if (refuse) return reply(400, { error: "Task task-stuck is not blocked", code: "invalid_request" });
      routes[PROJECT_NEEDS_YOU_URL] = { items: [], total: 0 };
      return { id: "task-stuck", status: "todo" };
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    const row = await cardOf("FOR-15");
    expect(within(row).getByText("At Test: Tests failed three times")).toBeInTheDocument();
    fireEvent.click(within(row).getByRole("button", { name: "Unblock FOR-15" }));
    expect(await within(needsYou).findByRole("alert")).toHaveTextContent("Task task-stuck is not blocked.");
    refuse = false;
    fireEvent.click(within(row).getByRole("button", { name: "Unblock FOR-15" }));
    // With nothing left there is no Needs you: what was done is said in the toast.
    await waitFor(() => expect(needsYou).not.toBeInTheDocument());
    expect(screen.getByRole("status")).toHaveTextContent("Unblocked FOR-15. It is back in the queue.");
    const sent = calls(fetchImpl, "POST", "/api/v1/tasks/task-stuck/unblock");
    expect(sent).toHaveLength(2);
    expect(sent[1].body).toEqual({ note: null });
  });

  it("lists a sprint ready to finish, and finishes it from its row", async () => {
    // Owner, 2026-11-24: the sprint page said "Ready to finish" and nothing led there.
    const routes = projectRoutes();
    const item = {
      kind: "finish_sprint",
      project_id: "foreman",
      project_name: "Foreman",
      sprint_id: "sprint-62",
      sprint_title: "Sprint 62: finish what's there",
      task_id: null,
      task_key: null,
      task_title: null,
      since: "2026-11-24T20:29:46Z",
      task_counts: { done: 10, cancelled: 0 },
    };
    routes[PROJECT_NEEDS_YOU_URL] = { items: [item], total: 1 };
    routes["PATCH /api/v1/sprints/sprint-62"] = () => {
      routes[PROJECT_NEEDS_YOU_URL] = { items: [], total: 0 };
      return { id: "sprint-62", status: "completed" };
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    const row = await cardOf("Sprint 62: finish what's there");
    expect(row).toHaveTextContent("Finish sprint");
    expect(row).toHaveTextContent("10 done");
    expect(within(row).getByRole("link", { name: "Sprint 62: finish what's there" })).toHaveAttribute(
      "href",
      "/dashboard/sprints/sprint-62",
    );
    fireEvent.click(within(row).getByRole("button", { name: "Finish Sprint 62: finish what's there" }));
    await waitFor(() => expect(needsYou).not.toBeInTheDocument());
    expect(screen.getByRole("status")).toHaveTextContent("Finished Sprint 62: finish what's there.");
    expect(calls(fetchImpl, "PATCH", "/api/v1/sprints/sprint-62")[0].body).toEqual({ status: "completed" });
  });

  it("a blocked task with no reason recorded says so", async () => {
    const routes = projectRoutes();
    routes[PROJECT_NEEDS_YOU_URL] = { items: [{ ...UNBLOCK_ITEM, blocked: { reason: null, step: null } }], total: 1 };
    await renderProject("/dashboard/projects/foreman", routes);
    expect(await cardOf("FOR-15")).toHaveTextContent("No reason recorded");
  });

  it("shows and names the branch's head when nothing was checked yet", async () => {
    const head = "e1e1e1e000000000000000000000000000000004";
    const item = { ...MERGE_ITEM, evidence: null, gate_version: { kind: "merge_approval", branch_sha: head, base_sha: null, fingerprint: null, plan_run_id: null, token: head } };
    const routes = projectRoutes({ needsYou: [item] });
    routes["POST /api/v1/tasks/task-merge/approve"] = { status: "approved", next_step: "merge", engine_resident: true, version: item.gate_version, version_named: true };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = await cardOf("FOR-14");
    expect(row).toHaveTextContent("Nothing checked yet, e1e1e1e");
    fireEvent.click(within(row).getByRole("button", { name: "Approve FOR-14" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Approved FOR-14 at e1e1e1e. Foreman goes on with Merge.");
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/task-merge/approve")[0].body).toEqual({ version: head });
  });

  it("approves a merge and reloads", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/tasks/task-merge/approve"] = () => {
      routes[PROJECT_NEEDS_YOU_URL] = { items: [UNBLOCK_ITEM], total: 1 };
      return { status: "approved", next_step: "merge", engine_resident: true, message: "Decision recorded." };
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    const unblock = await cardOf("FOR-15");
    expect(within(unblock).getByRole("link", { name: UNBLOCK_ITEM.task_title })).toHaveAttribute(
      "href",
      "/dashboard/tasks/task-stuck",
    );

    const approve = within(needsYou).getByRole("button", { name: "Approve FOR-14" });
    const merge = approve.closest("li");
    expect(merge).toHaveTextContent("Tests passed, review approved, b232eb1");
    expect(within(merge).getByText("Tests passed")).toHaveClass("checks__passed");
    fireEvent.click(approve);
    await waitFor(() => expect(within(needsYou).queryByText("FOR-14")).toBeNull());
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/task-merge/approve")).toHaveLength(1);
    // It names the commit the row shows: refused if the branch moved since.
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/task-merge/approve")[0].body).toEqual({ version: "b232eb1aa0c0ffee" });
    expect(calls(fetchImpl, "GET", PROJECT_NEEDS_YOU_URL.slice(4))).toHaveLength(2);
    expect(screen.getByRole("status")).toHaveTextContent("Approved FOR-14. Foreman goes on with Merge.");
    expect(within(needsYou).queryByRole("status")).toBeNull();
  });
});

describe("a question in Needs you", () => {
  const ASKED = {
    ...UNBLOCK_ITEM,
    kind: "answer_question",
    task_id: "task-ask",
    task_key: "FOR-16",
    task_title: "Store the thing",
    question: { question: "Which store holds `it`?", options: ["Postgres", "A file"], recommendation: { option: 1, why: "One source of truth." }, step: "develop" },
  };

  it("is answered with one of its options, the recommended one marked, and in one's own words on the task", async () => {
    const routes = projectRoutes({ needsYou: [ASKED] });
    routes["POST /api/v1/tasks/task-ask/answer"] = () => {
      routes[PROJECT_NEEDS_YOU_URL] = { items: [], total: 0 };
      return { status: "answered", message: "Answered FOR-16." };
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const card = await cardOf("FOR-16");
    expect(card).toHaveTextContent("Which store holds it?");
    expect(within(card).getAllByRole("button").map((button) => button.textContent)).toEqual(["Postgres Recommended", "A file", "Answer"]);
    fireEvent.click(within(card).getByRole("button", { name: "A file" }));
    // With nothing left there is no Needs you at all.
    await waitFor(() => expect(screen.queryByRole("region", { name: /Needs you/ })).toBeNull());
    expect(calls(fetchImpl, "POST", "/api/v1/tasks/task-ask/answer")[0].body).toEqual({ option: 2, text: null });
    expect(screen.getByRole("status")).toHaveTextContent("Answered FOR-16.");
  });

  it("leads to the task for an answer in one's own words", async () => {
    await renderProject("/dashboard/projects/foreman", projectRoutes({ needsYou: [ASKED] }));
    fireEvent.click(within(await cardOf("FOR-16")).getByRole("button", { name: "Answer FOR-16" }));
    expect(window.location.pathname).toBe("/dashboard/tasks/task-ask");
  });
});

describe("a proposed sprint order", () => {
  it("is listed with its proposal and settled by accepting or rejecting it", async () => {
    for (const [name, resolution] of [["Accept", "accepted"], ["Reject", "rejected"]]) {
      cleanup();
      const routes = projectRoutes();
      routes[PROJECT_NEEDS_YOU_URL] = { items: [ORDER_ITEM], total: 1 };
      routes["PATCH /api/v1/gates/gate-1"] = () => {
        routes[PROJECT_NEEDS_YOU_URL] = { items: [], total: 0 };
        return { id: "gate-1", status: resolution };
      };
      const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
      const needsYou = screen.getByRole("region", { name: /Needs you/ });
      const row = await cardOf("Sprint order");
      expect(within(row).getByRole("link", { name: ORDER_ITEM.gate.conflict_description })).toHaveAttribute(
        "href",
        "/dashboard/sprints/sprint-56",
      );
      expect(
        within(row).getByText(
          "Proposed: Sprint 56: engine truthfulness → Sprint 57: panels. Schema first.",
        ),
      ).toBeInTheDocument();

      fireEvent.click(within(row).getByRole("button", { name: `${name} the proposed sprint order` }));
      await waitFor(() => expect(needsYou).not.toBeInTheDocument());
      const sent = calls(fetchImpl, "PATCH", "/api/v1/gates/gate-1");
      expect(sent).toHaveLength(1);
      expect(sent[0].body).toEqual({ resolution });
      expect(screen.getByRole("status")).toHaveTextContent(
        name === "Accept" ? "Sprint order accepted" : "Sprint order rejected",
      );
    }
  });
});

describe("the current sprint", () => {
  const SECOND = sprintTask("task-y", {
    task_key: "FOR-17",
    title: "Keep who asked",
    status: "in_progress",
    workflow_current_step: "test",
    running: { role: "_builtin:run_tests", started_at: on("11-11"), worker: "gpu-box", last: null, said: null },
  });
  const [RUNNING] = ACTIVE_TASKS;
  const saying = (text, at = on("11-11")) => ({ ...RUNNING, running: { ...RUNNING.running, said: { text, at } } });
  const withTasks = (tasks, options) => ({ ...projectRoutes(options), [ACTIVE_TASKS_URL]: { tasks } });
  const block = (title = ACTIVE.title) => screen.findByRole("region", { name: title });
  const items = async (title) => within(await within(await block(title)).findByRole("list", { name: "Running tasks" })).getAllByRole("listitem");

  it("has its goal, its figures and the way to every task", async () => {
    await renderProject();
    const section = await block();
    expect(within(section).getByRole("link", { name: ACTIVE.title })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    expect(section).toHaveTextContent("What the engine records is what happened.");
    await waitFor(() => expect(section).toHaveTextContent("1 of 4 done, 1 running, 3 need you"));
    expect(within(section).getByText("3 need you")).toHaveClass("attention");
    expect(section).toHaveTextContent("$1.31");
    expect(section).toHaveTextContent("Since 11 Nov");
    expect(within(section).getByRole("link", { name: "All 4 tasks" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
  });

  it("lists the tasks that run, and none that waits, is blocked, queued or done", async () => {
    await renderProject("/dashboard/projects/foreman", withTasks([saying("Every row says who."), SECOND, ...ACTIVE_TASKS.slice(1)]));
    const [first, second, ...others] = await items();
    expect(others).toEqual([]);
    expect(within(first).getByRole("link", { name: "Say who did it" })).toHaveAttribute("href", "/dashboard/tasks/task-x");
    expect(within(first).getByText("Running")).toBeInTheDocument();
    expect(first).toHaveTextContent("FOR-13, in Develop since 11 Nov on This server");
    expect(first).toHaveTextContent("Every row says who.");
    // Nothing was said in a step without an agent: what the step does.
    expect(second).toHaveTextContent("FOR-17, in Test since 11 Nov on gpu-box");
    expect(second).toHaveTextContent("Running the project's tests.");
    expect(await block()).toHaveTextContent("2 running");
  });

  it("says what the step does while its agent has said nothing", async () => {
    await renderProject();
    const [only] = await items();
    expect(only).toHaveTextContent("Editing src/feed.js.");
  });

  it("changes the message without a reload when the agent says something", async () => {
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", withTasks([saying("Reading the feed.")]));
    const [row] = await items();
    expect(row).toHaveTextContent("Reading the feed.");
    const read = calls(fetchImpl, "GET", ACTIVE_TASKS_URL.slice(4)).length;
    const say = (text, timestamp, task_id = "task-x") =>
      act(() => publishProjectEvent({ event_type: "agent.message", task_id, timestamp, payload: { text } }));
    say("The rows are **written**.", on("11-12"));
    expect(row).toHaveTextContent("The rows are written.");
    expect(row).not.toHaveTextContent("Reading the feed.");
    // One of another task, and an old one the stream begins with, change nothing here.
    say("Something else.", on("11-12"), "task-y");
    say("What an earlier step said.", on("11-01"));
    expect(row).toHaveTextContent("The rows are written.");
    expect(calls(fetchImpl, "GET", ACTIVE_TASKS_URL.slice(4))).toHaveLength(read);
  });

  it("says when none runs, and what the tasks could not be read for", async () => {
    await renderProject("/dashboard/projects/foreman", withTasks(ACTIVE_TASKS.slice(1)));
    expect(await within(await block()).findByText("No task is running.")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Running tasks" })).toBeNull();
    cleanup();
    await renderProject("/dashboard/projects/foreman", { ...projectRoutes(), [ACTIVE_TASKS_URL]: reply(500, { error: "The database is locked", code: "internal_error" }) });
    expect(await main().findByRole("alert")).toHaveTextContent("The database is locked.");
  });

  it("is read again after a decision about one of its tasks", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/tasks/task-stuck/unblock"] = () => {
      routes[ACTIVE_TASKS_URL] = { tasks: [] };
      return { id: "task-stuck", status: "todo" };
    };
    await renderProject("/dashboard/projects/foreman", routes);
    await items();
    fireEvent.click(await screen.findByRole("button", { name: "Unblock FOR-15" }));
    expect(await screen.findByText("No task is running.")).toBeInTheDocument();
  });

  it("is none when no sprint is active, and the next ones and the finished stay", async () => {
    await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [PLANNED] }));
    expect(await within(await block("Current sprint")).findByText("No sprint is active.")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Running tasks" })).toBeNull();
    expect(within(screen.getByRole("list", { name: "Next sprints" })).getByRole("link", { name: PLANNED.title })).toBeInTheDocument();
    expect(await screen.findByRole("list", { name: "Finished sprints" })).toBeInTheDocument();
  });

  it("is in Needs you with Finish once every task is done, above the sprint itself", async () => {
    const queue = [{ ...ACTIVE, ready_to_finish: true, task_counts: { ...counts({ done: 4 }), total: 4 } }];
    const finish = {
      ...UNBLOCK_ITEM, kind: "finish_sprint", task_id: null, task_key: null, task_title: null, blocked: undefined,
      sprint_title: ACTIVE.title, task_counts: { done: 4, cancelled: 0 },
    };
    const routes = withWork(
      { ...projectRoutes({ queue, needsYou: [finish] }), [ACTIVE_TASKS_URL]: { tasks: [sprintTask("t-1", { status: "done" })] } },
      "ready_to_finish",
    );
    await renderProject("/dashboard/projects/foreman", routes);
    expect(within(topBar()).getByRole("button", { name: "Ready to finish" })).toBeInTheDocument();
    const item = await cardOf("Finish sprint");
    expect(within(item).getByRole("button", { name: `Finish ${ACTIVE.title}` })).toBeInTheDocument();
    expect(await block()).toHaveTextContent("4 of 4 done");
    expect(needsYouRegion().compareDocumentPosition(await block()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});

describe("the arrangement of the page", () => {
  it("is what needs the person, the current sprint, then the next ones, the finished ones and the project", async () => {
    await renderProject("/dashboard/projects/foreman", { ...projectRoutes(), [BRANCH_URL]: { branch: "main", tests: { commit: "7c814c0aa", at: on("11-11"), passed: true, commits_since: 0, counts: null, task_id: "t", task_key: "FOR-12", sprint_id: null } } });
    await screen.findByText("Tests on main");
    await main().findByRole("list", { name: "Finished sprints" });
    const titles = main().getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent);
    expect(titles).toEqual([expect.stringMatching(/^Needs you/), ACTIVE.title, expect.stringMatching(/^Next sprints/), "Finished sprints", "Project"]);
    const aside = within(screen.getByRole("complementary", { name: "Other sprints and the project" }));
    expect(aside.getAllByRole("heading", { level: 2 })).toHaveLength(3);
  });

  it("begins with what holds the work or the sprint when nothing needs the person", async () => {
    await renderProject("/dashboard/projects/foreman", projectRoutes({ needsYou: [] }));
    await main().findByRole("region", { name: ACTIVE.title });
    expect(screen.queryByRole("region", { name: /Needs you/ })).toBeNull();
    expect(screen.queryByText("Nothing needs you.")).toBeNull();
  });
});

describe("who works for the project, and its default branch", () => {
  it("lists this server and the workers with what each runs, and one that does not answer", async () => {
    const routes = projectRoutes();
    routes["GET /api/v1/projects/foreman/machines"].machines = [
      ...routes["GET /api/v1/projects/foreman/machines"].machines,
      { kind: "worker", name: "laptop", working: true, last_seen_at: on("11-02"), steps: [] },
    ];
    await renderProject("/dashboard/projects/foreman", routes);
    const list = (await screen.findByText("Works on")).closest("section");
    const items = within(list).getAllByRole("listitem").map((item) => item.textContent);
    expect(items).toEqual(["This server1 stepFOR-13 Develop", "gpu-boxFree", "laptopNot seenLast answer on 2 Nov"]);
    expect(within(list).getByRole("link", { name: "FOR-13" })).toHaveAttribute("href", "/dashboard/tasks/task-x");
    expect(within(list).getByRole("link", { name: "Resources" })).toHaveAttribute("href", "/dashboard/machines/resources?project=foreman");
  });

  const tests = { commit: "7c814c0aa", at: on("11-11"), passed: true, commits_since: 0, counts: null, task_id: "task-done", task_key: "FOR-12", sprint_id: null };

  it("says whether the branch passes its tests, of the commit they ran on", async () => {
    await renderProject("/dashboard/projects/foreman", { ...projectRoutes(), [BRANCH_URL]: { branch: "main", tests } });
    const group = (await screen.findByText("Tests on main")).closest("section");
    // What passes is plain text: a colour is for what failed.
    expect(within(group).getByText("Pass")).not.toHaveAttribute("class");
    expect(group).toHaveTextContent("7c814c0");
    expect(within(group).getByRole("link", { name: "FOR-12" })).toHaveAttribute("href", "/dashboard/tasks/task-done");
  });

  it("says nothing of the branch once other commits followed, and has no line where nothing is known", async () => {
    await renderProject("/dashboard/projects/foreman", { ...projectRoutes(), [BRANCH_URL]: { branch: "main", tests: { ...tests, commits_since: 2 } } });
    const group = (await screen.findByText("Tests on main")).closest("section");
    expect(within(group).queryByText("Pass")).toBeNull();
    expect(group).toHaveTextContent("2 commits since the last tested one");
    cleanup();
    await renderProject();
    await screen.findByText("Works on");
    expect(screen.queryByText("Tests on main")).toBeNull();
  });
});

describe("CI on the default branch", () => {
  const JOB = { name: "tests (3.12) <b>now</b>", url: "https://github.com/olga/shop/actions/runs/1/job/2" };
  const commit = { commit: "abc1234def", branch: "main", settled_at: on("11-11"), jobs: [JOB], tasks: [{ id: "t", task_key: "FOR-12", title: "Add a cart" }] };
  const failing = {
    ...UNBLOCK_ITEM, kind: "ci_failed", sprint_id: "", sprint_title: null, task_id: null, task_key: null, task_title: null, blocked: undefined,
    count: 2, ci: { ...commit, red_since: "1234567aaa" },
  };
  const withCi = (ci) => ({ ...projectRoutes({ needsYou: [] }), [BRANCH_URL]: { branch: "main", tests: null, ci: { reads: true, ...ci } } });

  it("waits in Needs you with the commit, the task and the job, until it is put aside", async () => {
    const routes = projectRoutes({ needsYou: [failing] });
    routes["POST /api/v1/projects/foreman/ci/aside"] = () => {
      routes[PROJECT_NEEDS_YOU_URL] = { items: [], total: 0 };
      return { waiting: [] };
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = await cardOf("CI failed");
    // A job's name is text from outside: shown as it is, and its address is Foreman's own.
    const link = within(row).getByRole("link", { name: '"tests (3.12) <b>now</b>" failed on main at abc1234' });
    expect(link).toHaveAttribute("href", JOB.url);
    expect(link).toHaveAttribute("rel", "noreferrer");
    expect(row).toHaveTextContent("Merged with FOR-12 Add a cart. Failing since 1234567");
    fireEvent.click(within(row).getByRole("button", { name: "Put CI's failure aside" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: /Needs you/ })).toBeNull());
    const sent = fetchImpl.calls.filter((call) => call.method === "POST" && call.url.endsWith("/ci/aside"));
    expect(sent.map((call) => call.body)).toEqual([{ commit: "abc1234def", reason: null }]);
  });

  it.each([
    ["passed", "Pass", "abc1234"],
    ["failed", "Fail", '"tests (3.12) <b>now</b>"'],
    ["waiting", "No result yet", "CI has no result yet"],
    ["none", "No result", "CI was cancelled"],
    ["not_read", "Could not be read", "GitHub did not answer"],
  ])("says %s beside the branch's tests", async (state, word, under) => {
    await renderProject("/dashboard/projects/foreman", withCi({ state, commit, words: under }));
    const line = (await screen.findByText("CI on main")).parentElement;
    expect(within(line).getByText(word)).toBeInTheDocument();
    expect(line).toHaveTextContent(under);
    if (state !== "passed") expect(within(line).queryByText("Pass")).toBeNull();
  });

  it("has no line where CI is not read: the settings say why", async () => {
    await renderProject("/dashboard/projects/foreman", withCi({ reads: false, state: "not_read", words: "CI of main is not read." }));
    await screen.findByText("Works on");
    expect(screen.queryByText("CI on main")).toBeNull();
  });
});

describe("the project's sprints", () => {
  it("has the next ones in the order they run, each with its goal, and New sprint", async () => {
    const next = sprint("p0", "Say when a train is full", "planned", { goal: "A person sees it before they buy.", task_counts: { ...counts({ todo: 2 }), total: 2 } });
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [ACTIVE, next, PLANNED] }));
    const list = await screen.findByRole("list", { name: "Next sprints" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows.map((row) => within(row).getByRole("link").textContent)).toEqual([next.title, PLANNED.title]);
    expect(within(rows[1]).getByRole("link", { name: PLANNED.title })).toHaveAttribute("href", "/dashboard/sprints/sprint-57");
    expect(rows[0]).toHaveTextContent("A person sees it before they buy.2 tasks");
    expect(rows[1]).toHaveTextContent("No tasks");
    expect(screen.getByRole("heading", { name: /^Next sprints/ })).toHaveTextContent("2");
    expect(main().getByRole("button", { name: "New sprint" })).toBeInTheDocument();
    expect(calls(fetchImpl, "GET", QUEUE_URL.slice(4))).toHaveLength(1);
  });

  it("says that none is planned", async () => {
    await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [ACTIVE] }));
    expect(await screen.findByText("No sprint is planned.")).toBeInTheDocument();
    expect(main().getByRole("button", { name: "New sprint" })).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: ACTIVE.title })).toBeInTheDocument();
  });

  it("shows five of more next sprints than finished ones, with a way to see the rest", async () => {
    const planned = Array.from({ length: 7 }, (_, index) => sprint(`p${index}`, `Planned ${index}`, "planned"));
    await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [ACTIVE, ...planned], finished: FINISHED.slice(0, 2) }));
    await main().findByText("Planned 4");
    expect(main().queryByText("Planned 5")).toBeNull();
    expect(within(await screen.findByRole("list", { name: "Finished sprints" })).getAllByRole("listitem")).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "Show all 7 planned" }));
    expect(main().getByText("Planned 6")).toBeInTheDocument();
  });

  it("has the last five finished ones, and the way to all of them", async () => {
    const { fetchImpl } = await renderProject();
    const list = await screen.findByRole("list", { name: "Finished sprints" });
    expect(within(list).getAllByRole("link").map((link) => link.textContent)).toEqual(FINISHED.slice(0, 5).map((each) => each.title));
    expect(within(list).getByRole("link", { name: FINISHED[0].title })).toHaveAttribute("href", "/dashboard/sprints/sprint-55");
    expect(within(list).getAllByRole("listitem")[0]).toHaveTextContent("28 Oct, 1 task, $0.55");
    const all = main().getByRole("link", { name: "All 12 finished sprints" });
    expect(all).toHaveTextContent("All 12");
    expect(all).toHaveAttribute("href", "/dashboard/projects/foreman/finished-sprints");
    expect(calls(fetchImpl, "GET", FINISHED_SHOWN_URL.slice(4))).toHaveLength(1);
  });

  it("says so when no sprint has finished", async () => {
    await renderProject("/dashboard/projects/foreman", projectRoutes({ finished: [] }));
    expect(await screen.findByText("No sprint has finished yet.")).toBeInTheDocument();
  });

  it("creates a sprint through a keyboard-operable dialog", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/projects/foreman/sprints"] = () => {
      const created = sprint("sprint-59", "Sprint 59: more", "planned", { goal: "It works." });
      routes[QUEUE_URL] = { sprints: [ACTIVE, PLANNED, created], total: 3 };
      return created;
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const opener = screen.getByRole("button", { name: "New sprint" });

    opener.focus();
    fireEvent.click(opener);
    let dialog = screen.getByRole("dialog", { name: "New sprint" });
    expect(within(dialog).getByRole("textbox", { name: "Title" })).toHaveFocus();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(opener).toHaveFocus();

    fireEvent.click(opener);
    dialog = screen.getByRole("dialog", { name: "New sprint" });
    // Focus stays inside: Tab from the last control returns to the first (Close).
    const create = within(dialog).getByRole("button", { name: "Create sprint" });
    create.focus();
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(within(dialog).getByRole("button", { name: "Close" })).toHaveFocus();

    fireEvent.click(create);
    expect(within(dialog).getByText("A sprint needs a title.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/sprints")).toHaveLength(0);

    fireEvent.change(within(dialog).getByRole("textbox", { name: "Title" }), { target: { value: "Sprint 59: more" } });
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Goal (optional)" }), { target: { value: "It works." } });
    fireEvent.click(create);
    expect(await screen.findByRole("status")).toHaveTextContent("Sprint 59: more is planned, last in the queue.");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/sprints")[0].body).toEqual({
      title: "Sprint 59: more",
      goal: "It works.",
    });
    expect(await main().findByRole("link", { name: "Sprint 59: more" })).toBeInTheDocument();
  });

  it("keeps the dialog open with the API's sentence when creating fails", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/projects/foreman/sprints"] = reply(400, { error: "Sprint title is required.", code: "invalid_request" });
    await renderProject("/dashboard/projects/foreman", routes);
    fireEvent.click(screen.getByRole("button", { name: "New sprint" }));
    const dialog = screen.getByRole("dialog");
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Title" }), { target: { value: "x" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Create sprint" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Sprint title is required.");
  });
});

describe("the Activity page", () => {
  const dayTables = () => main().getAllByRole("table", { name: /^Activity, / });
  const rowsOf = (table) => within(table).getAllByRole("row").slice(1);
  // The time depends on the machine's time zone, so rows are compared without it.
  const cells = (row) => {
    const [when, ...rest] = within(row).getAllByRole("cell").map((cell) => cell.textContent);
    expect(when).toMatch(/^\d{2}:\d{2}$/);
    return rest;
  };
  /** Each day's heading with how many rows it has. */
  const days = () =>
    dayTables().map((table) => {
      const heading = within(table.closest("section")).getByRole("heading", { level: 2 }).textContent;
      expect(table).toHaveAccessibleName(`Activity, ${heading}`);
      return [heading, rowsOf(table).length];
    });
  const withItems = (items) => ({ ...projectRoutes(), [activityUrl()]: activityPage(items) });
  const choose = (menu, item) => {
    fireEvent.click(main().getByRole("button", { name: menu }));
    fireEvent.click(screen.getByRole("menuitem", { name: item }));
  };

  afterEach(() => vi.useRealTimers());

  it("says who did each thing: the person, the manager, the agent's role or Foreman", async () => {
    await renderActivity(
      withItems([
        stepRan("code_review", { outcome: "approve", role_id: "code_reviewer", actor: "agent:code_reviewer", duration_ms: 480_000, cost_usd: 1.4 }),
        happened("finding.reported", { part: "findings", finding_key: "FOR-F9", finding_title: "A title is cut", actor: "agent:developer" }),
        happened("human.task_unblocked", { part: "tasks", task_id: "task-stuck", task_key: "FOR-15", task_title: "Send triage events", actor: "ana" }),
        happened("plan_proposed", { sprint_id: "sprint-57", sprint_title: "Sprint 57: next", actor: "agent:manager" }),
        happened("engine_lost", { part: "worker" }),
        happened("sprint_finished", { sprint_id: "sprint-55", sprint_title: "Sprint 55: baseline", merged_count: 3 }),
      ]),
    );
    await screen.findByRole("table", { name: /^Activity, / });
    expect(dayTables().flatMap(rowsOf).map((row) => cells(row).at(-1))).toEqual(["Code reviewer", "Developer", "ana", "Manager", "Foreman", "Foreman"]);
  });

  it("has a row for each: its key, what happened to what, what it took, and leads to it", async () => {
    await renderActivity(
      withItems([
        stepRan("merge", { id: "run-7", role_id: "_builtin:merge", outcome: "success", commit_sha: "7c814c0aa", actor: "foreman", duration_ms: 2_460_000, cost_usd: 6.3 }),
        happened("human.task_blocked", { part: "tasks", task_id: "task-stuck", task_key: "FOR-15", task_title: "Send triage events", actor: "ana", detail: "waits for\nthe design" }),
        happened("human.task_unblocked", { part: "tasks", task_id: "task-stuck", task_key: "FOR-15", task_title: "Send triage events", actor: "ana", detail: "waits for the design" }),
        happened("finding.accepted", { part: "findings", finding_key: "FOR-F9", finding_title: "A title is cut", actor: "ana" }),
        happened("sprint_finished", { sprint_id: "sprint-55", sprint_title: "Sprint 55: baseline", merged_count: 3 }),
        happened("work_blocked", { part: "holds", sprint_title: null, actor: "ana", detail: "release freeze" }),
      ]),
    );
    const rows = rowsOf(await screen.findByRole("table", { name: /^Activity, / }));
    expect(rows.map(cells)).toEqual([
      ["FOR-13", "Merged as 7c814c0 Say who did it", "41 min, $6.30", "Foreman"],
      ["FOR-15", "Blocked: waits for the design Send triage events", "ana"],
      // The reason on the record is the block's: it is not said as one for unblocking.
      ["FOR-15", "Unblocked, was blocked: waits for the design Send triage events", "ana"],
      ["FOR-F9", "Finding accepted A title is cut", "ana"],
      ["", "Sprint finished Sprint 55: baseline", "3 tasks merged", "Foreman"],
      ["", "Workspace blocked: release freeze ", "ana"],
    ]);
    const href = (row) => within(row).queryByRole("link")?.getAttribute("href") ?? null;
    expect(rows.map(href)).toEqual([
      "/dashboard/tasks/task-x/activity?run=run-7",
      "/dashboard/tasks/task-stuck",
      "/dashboard/tasks/task-stuck",
      "/dashboard/projects/foreman/findings?finding=FOR-F9",
      "/dashboard/sprints/sprint-55",
      null,
    ]);
    // Where the line is cut, all of it is on hover.
    expect(within(rows[1]).getByRole("link")).toHaveAttribute("title", "waits for the design\nSend triage events");
    expect(within(rows[1]).getByText(/^Blocked/)).toHaveClass("tone-failed");
  });

  it("says a review's reason without its marks, and opens a reason whose row leads nowhere", async () => {
    await renderActivity(
      withItems([
        stepRan("review", { outcome: "steer", actor: "agent:code_reviewer", detail: "## Findings\n\n- **S2**: `ui.css` cuts\n- #12 is open" }),
        happened("work_blocked", { part: "holds", sprint_title: null, actor: "ana", detail: "release freeze" }),
      ]),
    );
    const [review, block] = rowsOf(await screen.findByRole("table", { name: /^Activity, / }));
    expect(review).toHaveTextContent("Sent back: Findings S2: ui.css cuts #12 is open");
    expect(within(review).getByText(/^Sent back/)).toHaveClass("feed__event--why");
    const reason = within(block).getByRole("button", { name: /release freeze/ });
    expect(reason).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(reason);
    expect(reason).toHaveAttribute("aria-expanded", "true");
    expect(within(block).getByText(/^Workspace blocked/)).not.toHaveClass("feed__event--why");
  });

  it("says a finished sprint's tag, and when it is not tagged", async () => {
    const finished = (fields) => happened("sprint_finished", { sprint_id: "s", sprint_title: "Sprint 56", merged_count: 2, ...fields });
    await renderActivity(
      withItems([
        finished({ checkpoint: { tag: null, sha: null, problem: "the repository has no commits" } }),
        finished({ checkpoint: { tag: "checkpoint-20261111-sprint-55", sha: "6f79f4a0123456789", problem: null } }),
      ]),
    );
    const rows = rowsOf(await screen.findByRole("table", { name: /^Activity, / }));
    expect(within(rows[0]).getByText("Sprint finished, not tagged: the repository has no commits")).toHaveClass("tone-failed");
    expect(rows[1]).toHaveTextContent("Sprint finished, tagged at 6f79f4a");
  });

  it("shows a sprint's whole title, with a colon in it and without, on one link", async () => {
    const titles = ["What Foreman keeps and says is right: waits, and what they wait for", "The new look, on every page", ": odd"];
    await renderActivity(withItems(titles.map((title, index) => happened("sprint_started", { sprint_id: `s${index}`, sprint_title: title }))));
    const links = within(await screen.findByRole("table", { name: /^Activity, / })).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual(titles.map((title) => `Sprint started ${title}`));
    links.forEach((link, index) => expect(link).toHaveAttribute("title", titles[index]));
  });

  it("pages 25 at a time with Earlier, and a day cut by the page's end goes on under its own heading", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date(2026, 11, 26, 12) });
    // Ten a day, newest first: the first page ends in the middle of 22 December.
    const all = Array.from({ length: 30 }, (_, index) =>
      happened("engine_paused", {
        at: new Date(2026, 11, 24 - Math.floor(index / 10), 20 - (index % 10)).toISOString(),
        actor: `person ${index}`,
      }),
    );
    const routes = projectRoutes();
    routes[activityUrl()] = activityPage(all.slice(0, 25), { total: 30 });
    routes[activityUrl({ offset: 25 })] = activityPage(all.slice(25), { total: 30 });
    const { fetchImpl } = await renderActivity(routes);
    await screen.findAllByRole("table", { name: /^Activity, / });
    expect(days()).toEqual([["Thursday 24 December", 10], ["Wednesday 23 December", 10], ["Tuesday 22 December", 5]]);
    fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
    expect(await screen.findByText("person 29")).toBeInTheDocument();
    expect(days()).toEqual([["Thursday 24 December", 10], ["Wednesday 23 December", 10], ["Tuesday 22 December", 10]]);
    expect(dayTables().flatMap(rowsOf).map((row) => cells(row).at(-1))).toEqual(all.map((each) => each.actor));
    expect(screen.queryByRole("button", { name: "Earlier" })).toBeNull();
    expect(calls(fetchImpl, "GET", activityUrl({ offset: 25 }).slice(4))).toHaveLength(1);
  });

  it("is filtered on the server by part, by who and by a key or a title", async () => {
    const routes = projectRoutes();
    routes["GET /api/v1/projects/foreman/activity/who"] = { who: ["ana", "agent:developer", "foreman"] };
    routes[activityUrl()] = activityPage([happened("engine_started", { actor: "ana" })]);
    routes[activityUrl({ parts: ["sprints"] })] = activityPage([happened("sprint_finished", { sprint_id: "s", sprint_title: "Sprint 55: baseline" })]);
    routes[activityUrl({ parts: ["sprints"], by: "ana" })] = activityPage([]);
    routes[activityUrl({ parts: ["sprints"], by: "ana", q: "FOR-9" })] = activityPage([]);
    const { fetchImpl } = await renderActivity(routes);
    await screen.findByText("Worker started");
    await waitFor(() => expect(document.title).toBe("Foreman, Activity · Foreman"));

    fireEvent.click(main().getByRole("button", { name: "What to show: Everything" }));
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual([
      "Everything", "Tasks", "Findings", "Sprints", "Pauses and blocks", "Worker",
    ]);
    fireEvent.click(screen.getByRole("menuitem", { name: "Sprints" }));
    expect(await main().findByRole("link", { name: /Sprint 55: baseline/ })).toBeInTheDocument();

    choose("Whose: Everybody", "ana");
    expect(await screen.findByText("Nothing matches.")).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox", { name: "Filter activity" }), { target: { value: " FOR-9 " } });
    await waitFor(() => expect(calls(fetchImpl, "GET", activityUrl({ parts: ["sprints"], by: "ana", q: "FOR-9" }).slice(4))).toHaveLength(1));
    // Who may be chosen is read once, not with each filter.
    expect(calls(fetchImpl, "GET", "/api/v1/projects/foreman/activity/who")).toHaveLength(1);
  });

  it("says when nothing has happened yet", async () => {
    await renderActivity(withItems([]));
    expect(await screen.findByText("Nothing has happened yet.")).toBeInTheDocument();
  });
});

describe("Finished sprints", () => {
  const FINISHED_PAGE = "/dashboard/projects/foreman/finished-sprints";

  it("has each with its goal, its tasks, how long it took, its spend and its date", async () => {
    const [first, ...others] = FINISHED;
    const whole = {
      ...first,
      goal: "Every number says where it is from.",
      started_at: "2026-10-28T07:00:00Z",
      completed_at: "2026-10-28T12:10:00Z",
      task_counts: { ...counts({ done: 8, cancelled: 1 }), total: 9 },
    };
    renderApp(FINISHED_PAGE, createFakeFetch(projectRoutes({ finished: [whole, ...others] })));
    expect(await screen.findByRole("heading", { level: 1, name: "Finished sprints" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "Finished sprints" });
    expect(within(table).getAllByRole("columnheader").map((header) => header.textContent)).toEqual(["Sprint", "Tasks", "Took", "Spend", "Finished"]);
    const row = within(table).getAllByRole("row")[1];
    expect(within(row).getByRole("link", { name: whole.title })).toHaveAttribute("href", "/dashboard/sprints/sprint-55");
    expect(within(row).getAllByRole("cell").map((cell) => cell.textContent)).toEqual([
      `${whole.title}${whole.goal}`, "9, 1 cancelled", "5 h 10 min", "$0.55", "28 Oct",
    ]);
    await waitFor(() => expect(document.title).toBe("Foreman, Finished sprints · Foreman"));
    // The queue is on the project's page alone.
    expect(main().queryByRole("list", { name: "Next sprints" })).toBeNull();
    expect(main().queryByText(PLANNED.title)).toBeNull();
  });

  it("pages and filters on the server", async () => {
    const routes = projectRoutes();
    routes[finishedUrl({ q: "55" })] = { sprints: [FINISHED[0]], total: 1 };
    routes[finishedUrl({ q: "nothing" })] = { sprints: [], total: 0 };
    const fetchImpl = createFakeFetch(routes);
    renderApp(FINISHED_PAGE, fetchImpl);
    const table = await screen.findByRole("table", { name: "Finished sprints" });
    expect(within(table).getAllByRole("row")).toHaveLength(11);

    fireEvent.click(screen.getByRole("button", { name: "Show 2 more" }));
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(13));
    expect(screen.queryByRole("button", { name: /Show .* more/ })).toBeNull();
    expect(calls(fetchImpl, "GET", finishedUrl({ offset: 10 }).slice(4))).toHaveLength(1);

    const filter = screen.getByRole("searchbox", { name: "Filter finished sprints" });
    fireEvent.change(filter, { target: { value: "55" } });
    await waitFor(() =>
      expect(within(screen.getByRole("table", { name: "Finished sprints" })).getAllByRole("row")).toHaveLength(2),
    );
    expect(calls(fetchImpl, "GET", finishedUrl({ q: "55" }).slice(4))).toHaveLength(1);

    fireEvent.change(filter, { target: { value: "nothing" } });
    expect(await screen.findByText("No finished sprint matches “nothing”.")).toBeInTheDocument();
  });

  it("says No sprint has finished yet when the list is empty without a filter", async () => {
    renderApp(FINISHED_PAGE, createFakeFetch(projectRoutes({ finished: [] })));
    expect(await main().findByText("No sprint has finished yet.")).toBeInTheDocument();
    expect(screen.queryByText(/matches “”/)).toBeNull();
  });

  it.each(["activity", "finished-sprints", "sprints"])("says at /%s when there is no such project", async (page) => {
    renderApp(`/dashboard/projects/nope/${page}`, createFakeFetch(projectRoutes()));
    expect(await screen.findByRole("heading", { name: "There is no project nope" })).toBeInTheDocument();
  });
});

describe("the page every sprint was listed on", () => {
  it("is the project's page now, and the address follows", async () => {
    renderApp("/dashboard/projects/foreman/sprints", createFakeFetch(projectRoutes()));
    const entries = window.history.length;
    expect(await screen.findByRole("list", { name: "Next sprints" })).toBeInTheDocument();
    expect(await screen.findByRole("region", { name: ACTIVE.title })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/dashboard/projects/foreman");
    // It took the old address's place: Back does not lead to it again.
    expect(window.history.length).toBe(entries);
  });
});

describe("the order of planned sprints", () => {
  const first = sprint("p0", "Planned first", "planned");
  const second = sprint("p1", "Planned second", "planned");

  it("moves a planned sprint earlier or later and reads the queue again", async () => {
    const routes = projectRoutes({ queue: [ACTIVE, first, second] });
    routes["POST /api/v1/sprints/p1/move"] = () => {
      routes[QUEUE_URL] = { sprints: [ACTIVE, second, first], total: 3 };
      return { id: "p1", order_index: 2, planned_order: ["p1", "p0"] };
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    await main().findByText("Planned second");
    // The ends of the queue cannot move past it; the active sprint has no order to change.
    expect(screen.getByRole("button", { name: "Move Planned first earlier" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Move Planned second later" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: `Move ${ACTIVE.title} later` })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Move Planned second earlier" }));
    await waitFor(() => expect(calls(fetchImpl, "POST", "/api/v1/sprints/p1/move")[0].body).toEqual({ direction: "up" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Move Planned second earlier" })).toBeDisabled());
  });

  it("offers no order controls with one planned sprint, and shows a refusal as a sentence", async () => {
    await renderProject();
    await main().findByText(PLANNED.title);
    expect(screen.queryByRole("button", { name: /^Move / })).toBeNull();
    cleanup();

    const routes = projectRoutes({ queue: [ACTIVE, first, second] });
    routes["POST /api/v1/sprints/p0/move"] = reply(400, { error: "Sprint 'Planned first' is active; only a planned sprint can be moved in the queue.", code: "invalid_request" });
    await renderProject("/dashboard/projects/foreman", routes);
    fireEvent.click(await screen.findByRole("button", { name: "Move Planned first later" }));
    expect(await screen.findByText(/only a planned sprint can be moved/)).toHaveAttribute("role", "alert");
  });
});

describe("requests in Needs you", () => {
  it("are one line that counts them and leads to the backlog", async () => {
    const routes = projectRoutes();
    routes[PROJECT_NEEDS_YOU_URL] = {
      items: [
        {
          kind: "answer_requests",
          project_id: "foreman",
          project_name: "Foreman",
          sprint_id: "foreman-backlog",
          sprint_title: "Backlog",
          task_id: null,
          task_key: null,
          task_title: null,
          since: "2026-11-16T10:00:00Z",
          count: 3,
        },
      ],
      total: 1,
    };
    renderApp("/dashboard/projects/foreman", createFakeFetch(routes));
    const link = await screen.findByRole("link", { name: "3 requests from agents and other systems" });
    expect(link).toHaveAttribute("href", "/dashboard/projects/foreman/backlog");
    expect(link.closest("li")).toHaveTextContent("Requests");
  });
});

describe("findings in Needs you", () => {
  const FINDINGS = {
    ...UNBLOCK_ITEM,
    kind: "decide_findings",
    sprint_id: null,
    sprint_title: null,
    task_id: null,
    task_key: null,
    task_title: null,
    blocked: undefined,
    count: 2,
    finding: { id: "f-9", finding_key: "FOR-F9", title: "A title is cut", severity: "S2" },
  };

  it("show the first with its answers, and the way to the others", async () => {
    const routes = projectRoutes({ needsYou: [FINDINGS] });
    routes["POST /api/v1/projects/foreman/findings/accept"] = () => {
      routes[PROJECT_NEEDS_YOU_URL] = { items: [], total: 0 };
      return { task: { id: "t-fix", task_key: "FOR-99" } };
    };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const card = await cardOf("FOR-F9");
    expect(card).toHaveTextContent("S2 finding");
    expect(within(card).getByRole("link", { name: "A title is cut" })).toHaveAttribute("href", "/dashboard/projects/foreman/findings?finding=FOR-F9");
    expect(within(card).getByRole("link", { name: "All 2 findings" })).toHaveAttribute(
      "href",
      "/dashboard/projects/foreman/findings?state=open%2Copen_again&severity=S1%2CS2",
    );
    fireEvent.click(within(card).getByRole("button", { name: "Accept FOR-F9" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Accepted FOR-F9. FOR-99 is filed to fix it.");
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/findings/accept")[0].body).toMatchObject({ findings: ["f-9"] });
    await waitFor(() => expect(screen.queryByRole("region", { name: /Needs you/ })).toBeNull());
  });

  it("are declined with a reason", async () => {
    const routes = projectRoutes({ needsYou: [FINDINGS] });
    routes["POST /api/v1/projects/foreman/findings/f-9/decline"] = { id: "f-9", state: "declined" };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    fireEvent.click(within(await cardOf("FOR-F9")).getByRole("button", { name: "Decline FOR-F9" }));
    const dialog = screen.getByRole("dialog", { name: "Decline FOR-F9" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Decline finding" }));
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/findings/f-9/decline")).toHaveLength(0);
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "As drawn." } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Decline finding" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Declined FOR-F9.");
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/findings/f-9/decline")[0].body).toMatchObject({ reason: "As drawn." });
  });
});
