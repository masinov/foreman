import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import {
  ACTIVE,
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
import { activityPage, happened, MERGE_ITEM, on, ORDER_ITEM, stepRan, UNBLOCK_ITEM, work, workspacePayload } from "../../testing/workspaceFixture";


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
  await screen.findByRole("heading", { level: 1, name: "Overview" });
  return { ...utils, fetchImpl };
}

async function renderActivity(routes = projectRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp("/dashboard/projects/foreman/activity", fetchImpl);
  await screen.findByRole("heading", { level: 1, name: "Activity" });
  return { ...utils, fetchImpl };
}

/** The Needs you of the Overview, and the card in it that says `text`. */
const needsYouRegion = () => screen.getByRole("region", { name: /Needs you/ });
const cardOf = async (text) => (await within(needsYouRegion()).findByText(text)).closest("li");

/** The page itself: the bar names the same sprints and tasks. */
const main = () => within(screen.getByRole("main"));

describe("the project's Overview", () => {
  it("has its work in the top bar and what needs the person, and no way to other pages", async () => {
    await renderProject();
    // The active sprint's status line: no name in it (ADR-0043).
    expect(within(topBar()).getByText("Working on FOR-13 Develop")).toBeInTheDocument();
    expect(topBar().querySelector(".status--running")).not.toBeNull();

    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    expect(await within(needsYou).findByText("FOR-14")).toBeInTheDocument();
    // One project: it is not named.
    expect(within(needsYou).queryByText("Foreman")).toBeNull();

    // Backlog, Activity and Settings are in the bar, not tabs or buttons here.
    const main = within(screen.getByRole("main"));
    expect(main.queryByRole("navigation")).toBeNull();
    for (const name of [/^Backlog/, /settings/i, "Activity"]) expect(main.queryByRole("link", { name })).toBeNull();
    await waitFor(() => expect(document.title).toBe("Foreman, Overview · Foreman"));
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
    const line = within(row).getByRole("button", { name: /^Paused since / });
    expect(line).toHaveTextContent("Paused since 2 Nov");
    expect(line).toHaveAttribute("title", "Paused by ana");
    fireEvent.click(line);
    expect(within(row).getByText("Paused by ana")).toBeInTheDocument();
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
    expect(within(row).getByRole("button", { name: /^Blocked since / })).toHaveAttribute(
      "title",
      "Blocked by ana: waiting for the design",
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
    expect(within(row).getByText("Waiting, no worker")).toBeInTheDocument();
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
    expect(within(row).getByText("Held: a role cannot be used")).toBeInTheDocument();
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
    await waitFor(() => expect(within(needsYou).queryByText("FOR-15")).toBeNull());
    expect(screen.getByRole("status")).toHaveTextContent("Unblocked FOR-15. It is back in the queue.");
    // Said in the toast, not above the box.
    expect(within(needsYou).queryByRole("status")).toBeNull();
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
    await waitFor(() => expect(within(needsYou).queryByText("Sprint 62: finish what's there")).toBeNull());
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
    expect(await screen.findByText("Nothing needs you.")).toBeInTheDocument();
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
      await waitFor(() => expect(within(needsYou).queryByText("Sprint order")).toBeNull());
      const sent = calls(fetchImpl, "PATCH", "/api/v1/gates/gate-1");
      expect(sent).toHaveLength(1);
      expect(sent[0].body).toEqual({ resolution });
      expect(screen.getByRole("status")).toHaveTextContent(
        name === "Accept" ? "Sprint order accepted" : "Sprint order rejected",
      );
    }
  });
});

describe("the tasks under way", () => {
  const table = () => screen.findByRole("table", { name: "Tasks under way" });

  it("are listed under their sprint, without the queued and the finished ones, and All tasks leads to every one", async () => {
    await renderProject();
    const rows = within(await table()).getAllByRole("row").slice(1);
    expect(rows.map((row) => within(row).getByRole("link").textContent)).toEqual(["Say who did it", "Send triage events"]);
    expect(main().queryByText("Queued work")).toBeNull();
    expect(main().queryByText("Finished work")).toBeNull();
    const [running, stuck] = rows;
    expect(within(running).getByRole("link")).toHaveAttribute("href", "/dashboard/tasks/task-x");
    expect(running).toHaveTextContent("FOR-13");
    expect(within(running).getByText("Develop, editing src/feed.js")).toBeInTheDocument();
    expect(running).toHaveTextContent("This server");
    expect(within(running).getByText("$1.20")).toHaveClass("figures");
    expect(within(stuck).getByText("Needs you")).toBeInTheDocument();
    expect(within(stuck).getByText("Test, blocked: Tests failed three times")).toBeInTheDocument();

    const sprintSection = screen.getByRole("region", { name: new RegExp(ACTIVE.title) });
    expect(within(sprintSection).getByRole("heading")).toHaveTextContent("1 of 4 done");
    expect(sprintSection).toHaveTextContent("$1.31");
    expect(sprintSection).toHaveTextContent("since 11 Nov");
    expect(within(sprintSection).getByRole("link", { name: "All tasks" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
  });

  it("says when none is, and what the tasks could not be read for", async () => {
    await renderProject("/dashboard/projects/foreman", { ...projectRoutes(), [ACTIVE_TASKS_URL]: { tasks: [sprintTask("t-1")] } });
    expect(await screen.findByText("No task is under way.")).toBeInTheDocument();
    cleanup();
    await renderProject("/dashboard/projects/foreman", { ...projectRoutes(), [ACTIVE_TASKS_URL]: reply(500, { error: "The database is locked", code: "internal_error" }) });
    expect(await main().findByRole("alert")).toHaveTextContent("The database is locked.");
  });

  it("are read again after a decision about one of them", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/tasks/task-stuck/unblock"] = () => {
      routes[ACTIVE_TASKS_URL] = { tasks: [] };
      return { id: "task-stuck", status: "todo" };
    };
    await renderProject("/dashboard/projects/foreman", routes);
    await table();
    fireEvent.click(await screen.findByRole("button", { name: "Unblock FOR-15" }));
    expect(await screen.findByText("No task is under way.")).toBeInTheDocument();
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
    const list = (await screen.findByText("Working for this project")).closest("section");
    const items = within(list).getAllByRole("listitem").map((item) => item.textContent);
    expect(items).toEqual(["This server1 stepFOR-13 Develop", "gpu-boxFree", "laptopNot seenLast answer on 2 Nov"]);
    expect(within(list).getByRole("link", { name: "FOR-13" })).toHaveAttribute("href", "/dashboard/tasks/task-x");
    expect(within(list).getByRole("link", { name: "Resources" })).toHaveAttribute("href", "/dashboard/machines/resources?project=foreman");
  });

  const tests = { commit: "7c814c0aa", at: on("11-11"), passed: true, commits_since: 0, counts: null, task_id: "task-done", task_key: "FOR-12", sprint_id: null };

  it("says whether the branch passes its tests, of the commit they ran on", async () => {
    await renderProject("/dashboard/projects/foreman", { ...projectRoutes(), [BRANCH_URL]: { branch: "main", tests } });
    const group = (await screen.findByText("Main")).closest("section");
    expect(within(group).getByText("Tests pass")).toBeInTheDocument();
    expect(group).toHaveTextContent("7c814c0");
    expect(within(group).getByRole("link", { name: "FOR-12" })).toHaveAttribute("href", "/dashboard/tasks/task-done");
  });

  it("says nothing of the branch once other commits followed, and has no group where nothing is known", async () => {
    await renderProject("/dashboard/projects/foreman", { ...projectRoutes(), [BRANCH_URL]: { branch: "main", tests: { ...tests, commits_since: 2 } } });
    const group = (await screen.findByText("Main")).closest("section");
    expect(within(group).queryByText("Tests pass")).toBeNull();
    expect(group).toHaveTextContent("2 commits since");
    cleanup();
    await renderProject();
    await screen.findByText("Working for this project");
    expect(screen.queryByText("Main")).toBeNull();
  });
});

describe("the project's sprints", () => {
  it("has the planned ones on the Overview in the order they run, with New sprint", async () => {
    const { fetchImpl } = await renderProject();
    const region = await screen.findByRole("region", { name: /^Next sprints/ });
    const rows = within(within(region).getByRole("table", { name: "Next sprints" })).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(1);
    expect(within(rows[0]).getByRole("link", { name: PLANNED.title })).toHaveAttribute("href", "/dashboard/sprints/sprint-57");
    expect(rows[0]).toHaveTextContent("No tasksPlanned");
    expect(within(region).getByRole("button", { name: "New sprint" })).toBeInTheDocument();
    expect(calls(fetchImpl, "GET", QUEUE_URL.slice(4))).toHaveLength(1);
  });

  it("says that none is planned, and that none is active", async () => {
    await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [] }));
    expect(await screen.findByText("No sprint is planned.")).toBeInTheDocument();
    expect(screen.getByText("No sprint is active.")).toBeInTheDocument();
  });

  it("caps planned sprints at five with a way to see the rest", async () => {
    const planned = Array.from({ length: 7 }, (_, index) => sprint(`p${index}`, `Planned ${index}`, "planned"));
    await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [ACTIVE, ...planned] }));
    await main().findByText("Planned 4");
    expect(main().queryByText("Planned 5")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show all 7 planned" }));
    expect(main().getByText("Planned 6")).toBeInTheDocument();
  });

  it("has the latest five finished ones on the Overview, and the way to all of them", async () => {
    const { fetchImpl } = await renderProject();
    const table = await screen.findByRole("table", { name: "Finished sprints" });
    expect(within(table).getAllByRole("link").map((link) => link.textContent)).toEqual(FINISHED.slice(0, 5).map((each) => each.title));
    expect(within(table).getByRole("link", { name: FINISHED[0].title })).toHaveAttribute("href", "/dashboard/sprints/sprint-55");
    expect(within(table).getAllByRole("row")[1]).toHaveTextContent("1 task$0.5528 Oct");
    expect(within(screen.getByRole("region", { name: /^Finished sprints/ })).getByRole("heading")).toHaveTextContent("12");
    expect(main().getByRole("link", { name: "All finished sprints" })).toHaveAttribute("href", "/dashboard/projects/foreman/sprints");
    expect(calls(fetchImpl, "GET", FINISHED_SHOWN_URL.slice(4))).toHaveLength(1);
  });

  it("lists the active, the planned and the finished ones on the page of its own", async () => {
    renderApp("/dashboard/projects/foreman/sprints", createFakeFetch(projectRoutes()));
    expect(await screen.findByRole("heading", { level: 1, name: "Sprints" })).toBeInTheDocument();
    const [, row] = within(await screen.findByRole("table", { name: "Active sprint" })).getAllByRole("row");
    expect(within(row).getByRole("link", { name: ACTIVE.title })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    expect(row).toHaveTextContent("1 of 4 done, 3 need you");
    expect(within(row).getByText("3 need you")).toHaveClass("attention");
    expect(within(row).getByText("Active")).toBeInTheDocument();
    expect(row).toHaveTextContent("$1.31since 11 Nov");
    expect(screen.getByRole("table", { name: "Next sprints" })).toBeInTheDocument();
    expect(await screen.findByRole("table", { name: "Finished sprints" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /Needs you/ })).toBeNull();
    await waitFor(() => expect(document.title).toBe("Foreman, Sprints · Foreman"));
  });

  it("says there how many of its tasks run and how many wait, as Projects does", async () => {
    const queue = [{ ...ACTIVE, task_counts: { ...ACTIVE.task_counts, blocked: 0, in_progress: 3 } }];
    const routes = withWork(projectRoutes({ queue }), "working", { task_key: "FOR-13", step: "develop", step_running: true, running: 2 });
    renderApp("/dashboard/projects/foreman/sprints", createFakeFetch(routes));
    const table = await screen.findByRole("table", { name: "Active sprint" });
    expect(await within(table).findByText("1 of 4 done, 2 running, 1 waiting")).toBeInTheDocument();
  });

  it("says Ready to finish there once every task of the active sprint is done or cancelled", async () => {
    renderApp("/dashboard/projects/foreman/sprints", createFakeFetch(projectRoutes({ queue: [{ ...ACTIVE, ready_to_finish: true }] })));
    const table = await screen.findByRole("table", { name: "Active sprint" });
    expect(within(table).getByText("Ready to finish")).toBeInTheDocument();
    expect(within(table).queryByText("Active")).toBeNull();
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

describe("every finished sprint", () => {
  it("is on the project's Sprints, which the address it had shows too", async () => {
    renderApp("/dashboard/projects/foreman/finished-sprints", createFakeFetch(projectRoutes()));
    expect(await screen.findByRole("heading", { level: 1, name: "Sprints" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "Finished sprints" });
    expect(within(table).getAllByRole("row")).toHaveLength(11);
    expect(screen.getByRole("button", { name: "Show 2 more" })).toBeInTheDocument();
    await waitFor(() => expect(document.title).toBe("Foreman, Sprints · Foreman"));
  });

  it("pages and filters on the server", async () => {
    const routes = projectRoutes();
    routes[finishedUrl({ q: "55" })] = { sprints: [FINISHED[0]], total: 1 };
    routes[finishedUrl({ q: "nothing" })] = { sprints: [], total: 0 };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard/projects/foreman/sprints", fetchImpl);
    const table = await screen.findByRole("table", { name: "Finished sprints" });
    expect(within(table).getAllByRole("row")[1]).toHaveTextContent("1 done$0.5528 Oct");
    expect(screen.getByRole("heading", { name: /^Finished sprints/ })).toHaveTextContent("12");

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
    renderApp("/dashboard/projects/foreman/sprints", createFakeFetch(projectRoutes({ finished: [] })));
    expect(await screen.findByText("No sprint has finished yet.")).toBeInTheDocument();
    expect(screen.queryByText(/matches “”/)).toBeNull();
  });

  it.each(["activity", "finished-sprints", "sprints"])("says at /%s when there is no such project", async (page) => {
    renderApp(`/dashboard/projects/nope/${page}`, createFakeFetch(projectRoutes()));
    expect(await screen.findByRole("heading", { name: "There is no project nope" })).toBeInTheDocument();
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
    expect(screen.queryByRole("columnheader", { name: "Order" })).toBeNull();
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
    expect(await screen.findByText("Nothing needs you.")).toBeInTheDocument();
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
