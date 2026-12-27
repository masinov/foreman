import { readFileSync } from "node:fs";
import { join } from "node:path";

import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import {
  ACTIVE,
  finishedUrl,
  FINISHED,
  FINISHED_SHOWN_URL,
  milestonesUrl,
  PLANNED,
  PROJECT_NEEDS_YOU_URL,
  projectRoutes,
  QUEUE_URL,
  sprint,
} from "../../testing/projectFixture";
import { MERGE_ITEM, milestone, on, ORDER_ITEM, UNBLOCK_ITEM, work, workspacePayload } from "../../testing/workspaceFixture";


function withWork(routes, state, fields = {}) {
  const payload = workspacePayload();
  payload.projects[0].work = work(state, fields);
  routes["GET /api/v1/workspace"] = payload;
  return routes;
}

function workSection() {
  return screen.getByRole("region", { name: "Work" });
}

function calls(fetchImpl, method, url) {
  return fetchImpl.calls.filter((call) => call.method === method && call.url === url);
}

async function renderProject(path = "/dashboard/projects/foreman", routes = projectRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp(path, fetchImpl);
  await screen.findByRole("heading", { level: 1, name: "Foreman" });
  return { ...utils, fetchImpl };
}

async function renderActivity(routes = projectRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  const utils = renderApp("/dashboard/projects/foreman/activity", fetchImpl);
  await screen.findByRole("heading", { level: 1, name: "Activity" });
  return { ...utils, fetchImpl };
}

/** The page itself: the bar names the same sprints and tasks. */
const main = () => within(screen.getByRole("main"));

describe("the project page head", () => {
  it("has the project's facts, its work and what needs the person, and no way to other pages", async () => {
    await renderProject();
    expect(document.querySelector(".facts")).toHaveTextContent(/\/srv\/foreman\s*main\s*development workflow/);

    // The active sprint's status line: no name in it (ADR-0043).
    expect(within(workSection()).getByText("Working on FOR-13 Develop")).toBeInTheDocument();
    expect(workSection().querySelector(".status--running")).not.toBeNull();

    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    expect(await within(needsYou).findByText("FOR-14")).toBeInTheDocument();
    // One project: no project column.
    expect(within(needsYou).queryByText("Foreman")).toBeNull();

    // Backlog, Activity and Settings are nodes of the bar, not tabs or buttons here.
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

describe("the work row", () => {
  it("offers Pause and Stop while a step runs, and sends them for the active sprint", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/sprints/sprint-56/pause"] = { task_ids: ["task-x"], task_keys: ["FOR-13", "FOR-14"] };
    routes["POST /api/v1/sprints/sprint-56/stop"] = { task_ids: ["task-x"], task_keys: ["FOR-13"] };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = workSection();
    // Nothing is paused: no Resume, and no Start worker while one runs.
    expect(within(row).queryByRole("button", { name: "Resume" })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Start worker" })).toBeNull();
    expect(within(row).getByRole("button", { name: "Stop" })).toHaveClass("button--danger");

    fireEvent.click(within(row).getByRole("button", { name: "Pause" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Paused FOR-13 and FOR-14.");
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/pause")).toHaveLength(1);
    // The head reloads to show what the work does next.
    await waitFor(() => expect(calls(fetchImpl, "GET", "/api/v1/workspace").length).toBeGreaterThanOrEqual(2));

    fireEvent.click(within(row).getByRole("button", { name: "Stop" }));
    expect(await screen.findByText("Stopped FOR-13.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/sprints/sprint-56/stop")).toHaveLength(1);
  });

  it("says the work is paused, with who and when on a tap, and offers Resume", async () => {
    const routes = withWork(projectRoutes(), "paused", {
      paused: 3, unfinished: 3, by: "ana", at: "2026-11-02T14:02:00Z",
    });
    routes["POST /api/v1/sprints/sprint-56/resume"] = { task_keys: ["FOR-13", "FOR-14", "FOR-15", "FOR-16"] };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const row = workSection();
    const line = within(row).getByRole("button", { name: /^Paused since / });
    expect(line).toHaveTextContent("Paused since 2 Nov");
    expect(line).toHaveAttribute("title", "Paused by ana");
    fireEvent.click(line);
    expect(within(row).getByText("Paused by ana")).toBeInTheDocument();
    // Everything is paused: nothing to pause, nothing running to stop.
    expect(within(row).queryByRole("button", { name: "Pause" })).toBeNull();
    expect(within(row).queryByRole("button", { name: "Stop" })).toBeNull();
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
    const row = workSection();
    expect(within(row).getByRole("button", { name: /^Blocked since / })).toHaveAttribute(
      "title",
      "Blocked by ana: waiting for the design",
    );
    expect(within(row).getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Blocked since 2 Nov",
      "Unblock",
    ]);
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
    const row = workSection();
    expect(within(row).getByText("Waiting, no worker")).toBeInTheDocument();
    fireEvent.click(within(row).getByRole("button", { name: "Start worker" }));
    expect(await within(row).findByRole("alert")).toHaveTextContent("Could not start a resident engine for foreman: no space left.");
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
    const waits = within(workSection()).getByRole("list", { name: "Usage limits" });
    expect(waits).toHaveTextContent("Codex usage limit until");
    expect(waits).toHaveTextContent("Waiting: FOR-13 Develop, FOR-14 Code review");
    fireEvent.click(within(waits).getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Asked the worker to try Codex again.")).toBeInTheDocument();
    expect(calls(fetchImpl, "POST", "/api/v1/projects/foreman/engine/commands").map((call) => call.body)).toEqual([
      { command: "retry", backend: "codex" },
    ]);
    await waitFor(() => expect(within(workSection()).queryByRole("list", { name: "Usage limits" })).toBeNull());
  });

  it("says which stored role keeps the project from running, and where it is corrected", async () => {
    const message = "Nothing runs for this project until role 'developer' can be used again. {task_title!r} cannot be filled.";
    const routes = withWork(projectRoutes(), "unusable_definitions", {
      unfinished: 2,
      unusable: { message, definitions: [{ kind: "role", id: "developer", reason: "{task_title!r} cannot be filled." }] },
    });
    await renderProject("/dashboard/projects/foreman", routes);
    const row = workSection();
    expect(within(row).getByText("Held: a role cannot be used")).toBeInTheDocument();
    expect(within(row).getByRole("status")).toHaveTextContent(message);
    expect(within(row).getByRole("link", { name: "Open the roles" })).toHaveAttribute(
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
    const row = workSection();
    expect(within(row).getByText("Not started")).toBeInTheDocument();
    expect(within(row).queryAllByRole("button")).toEqual([]);
  });

  it("shows a refused pause's sentence where the controls are", async () => {
    const routes = projectRoutes();
    routes["POST /api/v1/sprints/sprint-56/pause"] = reply(400, {
      error: "Nothing in sprint 'Sprint 56' can be paused.",
      code: "invalid_request",
    });
    await renderProject("/dashboard/projects/foreman", routes);
    fireEvent.click(within(workSection()).getByRole("button", { name: "Pause" }));
    expect(await within(workSection()).findByRole("alert")).toHaveTextContent("Nothing in sprint 'Sprint 56' can be paused.");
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
    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    const row = (await within(needsYou).findByText("Blocked sprint")).closest("tr");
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
    const row = (await within(needsYou).findByText("FOR-15")).closest("tr");
    expect(within(row).getByText("Tests failed three times")).toBeInTheDocument();
    expect(within(row).getByRole("cell", { name: "at Test" })).toBeInTheDocument();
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
    const row = (await within(needsYou).findByText("Sprint 62: finish what's there")).closest("tr");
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
    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    expect((await within(needsYou).findByText("FOR-15")).closest("tr")).toHaveTextContent("No reason recorded");
  });

  it("shows and names the branch's head when nothing was checked yet", async () => {
    const head = "e1e1e1e000000000000000000000000000000004";
    const item = { ...MERGE_ITEM, evidence: null, gate_version: { kind: "merge_approval", branch_sha: head, base_sha: null, fingerprint: null, plan_run_id: null, token: head } };
    const routes = projectRoutes({ needsYou: [item] });
    routes["POST /api/v1/tasks/task-merge/approve"] = { status: "approved", next_step: "merge", engine_resident: true, version: item.gate_version, version_named: true };
    const { fetchImpl } = await renderProject("/dashboard/projects/foreman", routes);
    const needsYou = screen.getByRole("region", { name: /Needs you/ });
    const row = (await within(needsYou).findByText("FOR-14")).closest("tr");
    expect(row).toHaveTextContent("nothing checked yet, e1e1e1e");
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
    const unblock = (await within(needsYou).findByText("FOR-15")).closest("tr");
    expect(within(unblock).getByRole("link", { name: UNBLOCK_ITEM.task_title })).toHaveAttribute(
      "href",
      "/dashboard/tasks/task-stuck",
    );

    const approve = within(needsYou).getByRole("button", { name: "Approve FOR-14" });
    expect(approve).toHaveClass("button--primary");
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
      const row = (await within(needsYou).findByText("Settle sprint order")).closest("tr");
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
      await waitFor(() => expect(within(needsYou).queryByText("Settle sprint order")).toBeNull());
      const sent = calls(fetchImpl, "PATCH", "/api/v1/gates/gate-1");
      expect(sent).toHaveLength(1);
      expect(sent[0].body).toEqual({ resolution });
      expect(screen.getByRole("status")).toHaveTextContent(
        name === "Accept" ? "Sprint order accepted" : "Sprint order rejected",
      );
    }
  });
});

describe("the sprint queue", () => {
  it("shows the queue only: active first, then planned, one line each with counts, dates and spend", async () => {
    const { fetchImpl } = await renderProject();
    const queue = await screen.findByRole("table", { name: "Sprint queue" });
    const rows = within(queue).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText("Active")).toBeInTheDocument();
    expect(within(rows[0]).getByRole("link", { name: ACTIVE.title })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    // The goal is on the sprint's own page, not under the title in the list.
    expect(within(rows[0]).queryByText(ACTIVE.goal)).toBeNull();
    expect(rows[0]).toHaveTextContent("3 need you, 1 done");
    // What waits for a user is amber wherever the counts appear.
    expect(within(rows[0]).getByText("3 need you")).toHaveClass("attention");
    expect(within(rows[0]).getByRole("cell", { name: "11 Nov" })).toBeInTheDocument();
    expect(within(rows[1]).getByText("not started")).toBeInTheDocument();
    expect(within(rows[0]).getByText("$1.31")).toHaveClass("figures");
    expect(within(rows[1]).getByText("Planned")).toBeInTheDocument();
    expect(within(rows[1]).getByRole("link", { name: PLANNED.title })).toBeInTheDocument();
    expect(within(queue).queryByText(FINISHED[0].title)).toBeNull();
    expect(calls(fetchImpl, "GET", QUEUE_URL.slice(4))).toHaveLength(1);
  });

  it("shows only the active sprint when nothing is planned, with no placeholder line", async () => {
    await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [ACTIVE] }));
    expect(await main().findByRole("link", { name: ACTIVE.title })).toBeInTheDocument();
    expect(screen.queryByText(/Foreman stops until a sprint is planned/)).toBeNull();
    expect(screen.queryByText("Planned")).toBeNull();
  });

  it("caps planned sprints at five with a way to see the rest", async () => {
    const planned = Array.from({ length: 7 }, (_, index) => sprint(`p${index}`, `Planned ${index}`, "planned"));
    await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [ACTIVE, ...planned] }));
    await main().findByText("Planned 4");
    expect(main().queryByText("Planned 5")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show all 7 planned" }));
    expect(main().getByText("Planned 6")).toBeInTheDocument();
  });

  it("says Ready to finish once every task of the active sprint is done or cancelled", async () => {
    await renderProject("/dashboard/projects/foreman", projectRoutes({ queue: [{ ...ACTIVE, ready_to_finish: true }] }));
    const queue = await screen.findByRole("table", { name: "Sprint queue" });
    expect(within(queue).getByText("Ready to finish")).toBeInTheDocument();
    expect(within(queue).queryByText("Active")).toBeNull();
  });

  it("has the latest five finished sprints under it, and the way to all of them", async () => {
    const { fetchImpl } = await renderProject();
    const table = await screen.findByRole("table", { name: "Finished sprints" });
    expect(within(table).getAllByRole("link").map((link) => link.textContent)).toEqual(FINISHED.slice(0, 5).map((each) => each.title));
    expect(within(table).getByRole("link", { name: FINISHED[0].title })).toHaveAttribute("href", "/dashboard/sprints/sprint-55");
    expect(within(table).getAllByRole("row")[1]).toHaveTextContent("1 done$0.5528 Oct");
    expect(within(within(table).getAllByRole("row")[1]).getByText("$0.55")).toHaveClass("figures");
    expect(main().getByRole("link", { name: "All 12 finished sprints" })).toHaveAttribute(
      "href",
      "/dashboard/projects/foreman/finished-sprints",
    );
    expect(calls(fetchImpl, "GET", FINISHED_SHOWN_URL.slice(4))).toHaveLength(1);
  });

  it("is one list under one heading, Sprints, as the drawing has it", async () => {
    await renderProject();
    const section = screen.getByRole("region", { name: "Sprints" });
    expect(await within(section).findByRole("table", { name: "Sprint queue" })).toBeInTheDocument();
    expect(await within(section).findByRole("table", { name: "Finished sprints" })).toBeInTheDocument();
    expect(within(section).getAllByRole("heading").map((heading) => heading.textContent)).toEqual(["Sprints"]);
  });

  it("puts New sprint beside the page's title, where a page's actions are", async () => {
    await renderProject();
    const title = screen.getByRole("heading", { level: 1 });
    expect(within(title.closest(".title-block")).getByRole("button", { name: "New sprint" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "New sprint" })).toHaveLength(1);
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
    fireEvent.change(within(dialog).getByRole("textbox", { name: "Goal" }), { target: { value: "It works." } });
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
  const sprintKinds = ["sprint_started", "sprint_finished", "plan_confirmed"];
  const CLOCK = /^\d{2}:\d{2}$/;
  // When is the time alone; it depends on the machine's time zone, so rows are compared without it.
  const cells = (row) => {
    const [when, ...rest] = within(row).getAllByRole("cell").map((cell) => cell.textContent);
    expect(when).toMatch(CLOCK);
    return rest;
  };
  const dayTables = () => main().getAllByRole("table", { name: /^Activity, / });
  const rowsOf = (table) => within(table).getAllByRole("row").slice(1);
  /** Each day's heading with how many rows it has. */
  const days = () =>
    dayTables().map((table) => {
      const heading = within(table.closest("section")).getByRole("heading", { level: 2 }).textContent;
      expect(table).toHaveAccessibleName(`Activity, ${heading}`);
      return [heading, rowsOf(table).length];
    });

  afterEach(() => vi.useRealTimers());

  it("is one line per row: when, what happened, to what, and who", async () => {
    const routes = projectRoutes();
    routes[milestonesUrl()] = {
      milestones: [
        milestone("engine_lost", {}),
        milestone("engine_stopped", { actor: "ana" }),
        milestone("sprint_finished", { sprint_id: "sprint-55", sprint_title: "Sprint 55: baseline", merged_count: 3 }),
        milestone("plan_confirmed", { sprint_id: "sprint-57", sprint_title: "Sprint 57: structure", actor: "masis", detail: "Eight tasks reach the goal." }),
        milestone("sprint_started", { sprint_id: "sprint-54", sprint_title: "Sprint 54" }),
        // Started from the dashboard: Foreman recorded the channel, not a name.
        milestone("engine_started", { actor: "dashboard" }),
        milestone("work_blocked", { sprint_title: "Workspace", actor: "ana", detail: "release freeze" }),
      ],
      total: 7,
    };
    await renderActivity(routes);
    const table = await screen.findByRole("table", { name: /^Activity, / });
    expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual([
      "When",
      "What happened",
      "About",
      "By",
    ]);
    const rows = rowsOf(table);
    // Why follows what it happened to, quieter, in the rest of its line.
    expect(rows.map(cells)).toEqual([
      ["Died", expect.stringMatching(/^WorkerIt stopped without a word/), ""],
      ["Stopped", "Worker", "ana"],
      ["Finished", "Sprint 55: baseline3 tasks merged", ""],
      ["Plan confirmed", "Sprint 57: structureEight tasks reach the goal.", "masis"],
      ["Started", "Sprint 54", ""],
      ["Started", "Worker", "a user"],
      ["Blocked", "Workspacerelease freeze", "ana"],
    ]);
    // All of it is on hover too, for where the line is cut.
    expect(within(rows[6]).getByText("Blocked")).toHaveAttribute("title", "release freeze");
    expect(within(rows[2]).getByText("Finished")).toHaveAttribute("title", "3 tasks merged");
    expect(within(rows[3]).getByText("Plan confirmed")).toHaveAttribute("title", "Eight tasks reach the goal.");
    expect(within(rows[0]).getByText("Died")).toHaveClass("tone-failed");
    // A sprint's row leads to the sprint; the engine's leads nowhere.
    expect(rows[2]).toHaveClass("table__row--pickable");
    expect(rows[1]).not.toHaveClass("table__row--pickable");
    fireEvent.click(within(rows[2]).getByText("Finished"));
    expect(window.location.pathname).toBe("/dashboard/sprints/sprint-55");
  });

  it("says a finished sprint's tag, its name on hover, and when it is not tagged", async () => {
    const routes = projectRoutes();
    routes[milestonesUrl()] = {
      milestones: [
        milestone("sprint_finished", {
          sprint_id: "sprint-56",
          sprint_title: "Sprint 56",
          merged_count: 2,
          checkpoint: { tag: null, sha: null, problem: "the repository has no commits" },
        }),
        milestone("sprint_finished", {
          sprint_id: "sprint-55",
          sprint_title: "Sprint 55",
          merged_count: 3,
          checkpoint: { tag: "checkpoint-20261111-sprint-55", sha: "6f79f4a0123456789", problem: null },
        }),
      ],
      total: 2,
    };
    await renderActivity(routes);
    const rows = rowsOf(await screen.findByRole("table", { name: /^Activity, / }));
    const failed = within(rows[0]).getByText("Finished, not tagged");
    expect(failed).toHaveClass("tone-failed");
    expect(failed).toHaveAttribute("title", "2 tasks merged, not tagged: the repository has no commits");
    expect(rows[0]).toHaveTextContent("2 tasks merged, not tagged: the repository has no commits");
    expect(rows[1]).toHaveTextContent("3 tasks merged, tagged at 6f79f4a");
    expect(within(rows[1]).getByText("Finished")).toHaveAttribute(
      "title",
      "3 tasks merged, tagged checkpoint-20261111-sprint-55 at 6f79f4a",
    );
  });

  it("shows the project's sprint and worker events newest first", async () => {
    await renderActivity();
    await screen.findAllByRole("table", { name: /^Activity, / });
    expect(dayTables().flatMap(rowsOf).map(cells)).toEqual([
      ["Started", "Sprint 56: engine truthfulness", ""],
      ["Stopped", "Worker", "ana"],
    ]);
    expect(main().getByRole("link", { name: "Sprint 56: engine truthfulness" })).toHaveAttribute("href", "/dashboard/sprints/sprint-56");
    expect(screen.queryByRole("button", { name: "Earlier" })).toBeNull();
  });

  it("shows a sprint's whole title, with a colon in it and without, on one link", async () => {
    const titles = ["What Foreman keeps and says is right: waits, and what they wait for", "The new look, on every page", ": odd"];
    const routes = projectRoutes();
    routes[milestonesUrl()] = {
      milestones: titles.map((title, index) => milestone("sprint_finished", { sprint_id: `s${index}`, sprint_title: title })),
      total: 3,
    };
    await renderActivity(routes);
    const table = await screen.findByRole("table", { name: /^Activity, / });
    const links = within(table).getAllByRole("link");
    expect(links.map((link) => link.textContent)).toEqual(titles);
    expect(links.map((link) => link.getAttribute("title"))).toEqual(titles);
    links.forEach((link, index) => expect(link).toHaveAttribute("href", `/dashboard/sprints/s${index}`));
  });

  it("pages 25 at a time with Earlier, and a day cut by the page's end goes on under its own heading", async () => {
    vi.useFakeTimers({ toFake: ["Date"], now: new Date(2026, 11, 26, 12) });
    // Ten a day, newest first: the first page ends in the middle of 22 December.
    const all = Array.from({ length: 30 }, (_, index) =>
      milestone("engine_paused", {
        at: new Date(2026, 11, 24 - Math.floor(index / 10), 20 - (index % 10)).toISOString(),
        actor: `person ${index}`,
      }),
    );
    const routes = projectRoutes();
    routes[milestonesUrl()] = { milestones: all.slice(0, 25), total: 30 };
    routes[milestonesUrl({ offset: 25 })] = { milestones: all.slice(25), total: 30 };
    const { fetchImpl } = await renderActivity(routes);
    await screen.findAllByRole("table", { name: /^Activity, / });
    expect(days()).toEqual([["Thursday 24 December", 10], ["Wednesday 23 December", 10], ["Tuesday 22 December", 5]]);
    fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
    expect(await screen.findByText("person 29")).toBeInTheDocument();
    expect(days()).toEqual([["Thursday 24 December", 10], ["Wednesday 23 December", 10], ["Tuesday 22 December", 10]]);
    expect(dayTables().flatMap(rowsOf).map((row) => cells(row).at(-1))).toEqual(all.map((each) => each.actor));
    expect(screen.queryByRole("button", { name: "Earlier" })).toBeNull();
    expect(calls(fetchImpl, "GET", milestonesUrl({ offset: 25 }).slice(4))).toHaveLength(1);
  });

  it("filters by kind on the server", async () => {
    const routes = projectRoutes();
    routes[milestonesUrl({ kinds: sprintKinds })] = {
      milestones: [milestone("sprint_finished", { sprint_id: "sprint-55", sprint_title: "Sprint 55: baseline" })],
      total: 1,
    };
    routes[milestonesUrl({ kinds: ["engine_started", "engine_stopped", "engine_paused", "engine_resumed", "engine_lost"] })] = {
      milestones: [],
      total: 0,
    };
    const { fetchImpl } = await renderActivity(routes);
    const filters = screen.getByRole("group", { name: "Show" });
    // The filter is on a line of its own under the title, where other pages have their tabs.
    const title = screen.getByRole("heading", { level: 1, name: "Activity" }).closest(".title-block");
    expect(title).not.toContainElement(filters);
    expect(title.nextElementSibling).toContainElement(filters);
    expect(screen.queryByRole("region", { name: /Needs you/ })).toBeNull();
    await waitFor(() => expect(document.title).toBe("Foreman, Activity · Foreman"));
    expect(screen.queryByRole("button", { name: "New sprint" })).toBeNull();
    expect(within(filters).getAllByRole("button").map((button) => button.textContent)).toEqual([
      "All",
      "Sprints",
      "Pauses and blocks",
      "Worker",
    ]);
    expect(within(filters).getByRole("button", { name: "All" })).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(within(filters).getByRole("button", { name: "Sprints" }));
    expect(await main().findByRole("link", { name: "Sprint 55: baseline" })).toBeInTheDocument();
    expect(within(filters).getByRole("button", { name: "Sprints" })).toHaveAttribute("aria-pressed", "true");
    expect(calls(fetchImpl, "GET", milestonesUrl({ kinds: sprintKinds }).slice(4))).toHaveLength(1);

    fireEvent.click(within(filters).getByRole("button", { name: "Worker" }));
    expect(await screen.findByText("No worker has run yet.")).toBeInTheDocument();
  });
});

describe("the Finished sprints page", () => {
  it("is the whole list, open and paged on the server", async () => {
    renderApp("/dashboard/projects/foreman/finished-sprints", createFakeFetch(projectRoutes()));
    expect(await screen.findByRole("heading", { level: 1, name: "Finished sprints" })).toBeInTheDocument();
    const table = await screen.findByRole("table", { name: "Finished sprints" });
    expect(within(table).getAllByRole("row")).toHaveLength(11);
    expect(screen.getByRole("button", { name: "Show 2 more" })).toBeInTheDocument();
    await waitFor(() => expect(document.title).toBe("Foreman, Finished sprints · Foreman"));
  });

  it("pages and filters on the server", async () => {
    const routes = projectRoutes();
    routes[finishedUrl({ q: "55" })] = { sprints: [FINISHED[0]], total: 1 };
    routes[finishedUrl({ q: "nothing" })] = { sprints: [], total: 0 };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard/projects/foreman/finished-sprints", fetchImpl);
    const table = await screen.findByRole("table", { name: "Finished sprints" });
    expect(within(table).getAllByRole("row")[1]).toHaveTextContent("1 done$0.5528 Oct");
    expect(screen.getByText("Showing 10 of 12, newest first")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Show 2 more" }));
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(13));
    expect(screen.getByText("Showing all 12, newest first")).toBeInTheDocument();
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
    renderApp("/dashboard/projects/foreman/finished-sprints", createFakeFetch(projectRoutes({ finished: [] })));
    expect(await screen.findByText("No sprint has finished yet.")).toBeInTheDocument();
    expect(screen.queryByText(/matches “”/)).toBeNull();
  });

  it.each(["activity", "finished-sprints"])("says at /%s when there is no such project", async (page) => {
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
    expect(link.closest("tr")).toHaveTextContent("Answer requests");
  });
});

describe("findings in project Needs you", () => {
  it("shows undecided S1 and S2 findings on the project page", async () => {
    const routes = projectRoutes();
    routes[PROJECT_NEEDS_YOU_URL] = {
      items: [
        {
          kind: "decide_findings",
          project_id: "foreman",
          project_name: "Foreman",
          sprint_id: null,
          sprint_title: null,
          task_id: null,
          task_key: null,
          task_title: null,
          since: "2026-11-30T10:00:00Z",
          count: 1,
        },
      ],
      total: 1,
    };
    renderApp("/dashboard/projects/foreman", createFakeFetch(routes));
    const link = await screen.findByRole("link", { name: "1 finding to decide" });
    expect(link).toHaveAttribute(
      "href",
      "/dashboard/projects/foreman/findings?state=open%2Copen_again&severity=S1%2CS2",
    );
    expect(link.closest("tr")).toHaveTextContent("Decide findings");
  });
});

describe("the Needs you list", () => {
  it("has its lines from the page's left edge to its right one, the row's ground reaching past the words", () => {
    const css = readFileSync(join(process.cwd(), "src", "styles", "ui.css"), "utf8");
    expect(css).toMatch(/\.table-scroll\s*\{[^}]*margin-inline: calc\(-1 \* var\(--row-reach\)\);/);
    expect(css).toMatch(/\.table td:first-child[^{]*\{[^}]*padding-left: var\(--row-reach\);/);
    expect(css).toMatch(/\.table td:last-child[^{]*\{[^}]*padding-right: var\(--row-reach\);/);
  });
});

describe("a milestone whose sprint has one name and nothing after it", () => {
  it("has its link on the name, and no link without words", async () => {
    const routes = projectRoutes();
    routes[milestonesUrl({})] = { milestones: [milestone("sprint_finished", { sprint_id: "sprint-9", sprint_title: "The new look" })], total: 1 };
    renderApp("/dashboard/projects/foreman/activity", createFakeFetch(routes));
    const link = await within(await screen.findByRole("table", { name: /^Activity, / })).findByRole("link", { name: "The new look" });
    expect(link).toHaveAttribute("href", expect.stringContaining("sprint-9"));
    for (const each of within(screen.getByRole("main")).getAllByRole("link")) expect(each).toHaveTextContent(/\S/);
  });
});
