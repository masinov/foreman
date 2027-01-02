import { readFileSync } from "node:fs";
import { join } from "node:path";

import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";

import { youAreOn } from "../../app/manager";
import { matchRoute } from "../../app/routes";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { sprintRoutes } from "../../testing/sprintFixture";
import { projectRoutes } from "../../testing/projectFixture";
import { taskRoutes } from "../../testing/taskFixture";
import { workspaceRoutes } from "../../testing/workspaceFixture";
import { QUEUE_URL } from "../../testing/projectFixture";

const readStyles = (name) => readFileSync(join(process.cwd(), "src", "styles", name), "utf8");
const shellCss = readStyles("shell.css");

const HISTORY = "GET /api/v1/projects/foreman/meta/history?limit=30";
const MESSAGE = "POST /api/v1/projects/foreman/meta/message";
const SESSION = "DELETE /api/v1/projects/foreman/meta/session";

function turn(id, role, text, tool_uses = []) {
  return { id, role, text, tool_uses, origin: "chat", created_at: "2026-11-11T10:00:00Z" };
}

/** A reply the test writes line by line, like the server does. */
function controlledStream() {
  const encoder = new TextEncoder();
  let controller;
  const body = new ReadableStream({
    start(c) {
      controller = c;
    },
  });
  return {
    response: new Response(body, { status: 200, headers: { "Content-Type": "application/x-ndjson" } }),
    push: (line) => act(async () => controller.enqueue(encoder.encode(`${JSON.stringify(line)}\n`))),
    end: () => act(async () => controller.close()),
  };
}

function withManager(routes, history = { turns: [], has_more: false }) {
  return { ...routes, [HISTORY]: history };
}

function toggle() {
  return within(screen.getByRole("banner")).queryByRole("button", { name: "Manager" });
}

function panel() {
  return screen.getByRole("complementary", { name: "Manager" });
}

beforeEach(() => window.localStorage.clear());

describe("the Manager toggle", () => {
  it.each([
    ["a project page", "/dashboard/projects/foreman", projectRoutes],
    ["a project's Backlog", "/dashboard/projects/foreman/backlog", projectRoutes],
    ["a sprint page", "/dashboard/sprints/sprint-56", sprintRoutes],
  ])("is in the strip on %s, not pressed to start with", async (_name, path, routes) => {
    renderApp(path, createFakeFetch(withManager(routes())));
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(document.querySelector(".manager-slot")).toBeNull();
  });

  it.each([
    ["the workspace", "/dashboard"],
    ["workspace settings", "/dashboard/settings"],
    ["an unknown page", "/dashboard/nope"],
  ])("is not on %s", async (_name, path) => {
    window.localStorage.setItem("foreman.dashboard.manager.open", "true");
    renderApp(path, createFakeFetch(workspaceRoutes()));
    expect(toggle()).toBeNull();
    expect(document.querySelector(".manager-slot")).toBeNull();
  });

  it("opens and closes the side bar, remembers it, and keeps it across pages", async () => {
    const routes = withManager({ ...projectRoutes(), ...sprintRoutes(), ...taskRoutes() });
    const { unmount } = renderApp("/dashboard/projects/foreman", createFakeFetch(routes));
    fireEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    expect(within(panel()).getByRole("heading", { name: "Manager" })).toBeInTheDocument();
    expect(window.localStorage.getItem("foreman.dashboard.manager.open")).toBe("true");

    // Project to sprint: the same side bar stays open.
    fireEvent.click(await within(screen.getByRole("main")).findByRole("link", { name: "All 4 tasks" }));
    await screen.findByRole("heading", { level: 1, name: /Sprint 56/ });
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    expect(panel()).toBeInTheDocument();

    // On a task the side bar is the agents', remembered apart: it is closed
    // until the user opens it there (owner, 2026-11-24).
    unmount();
    const onTask = renderApp("/dashboard/tasks/task-merge", createFakeFetch(routes));
    expect(toggle()).toBeNull();
    await screen.findByRole("button", { name: "Agent" });
    expect(screen.queryByRole("complementary", { name: "Agent" })).toBeNull();
    onTask.unmount();
    // A new visit finds the manager's as it was left.
    renderApp("/dashboard/sprints/sprint-56", createFakeFetch(routes));
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    expect(await within(panel()).findByText("You are on: Sprint 56: engine truthfulness")).toBeInTheDocument();

    fireEvent.click(toggle());
    expect(document.querySelector(".manager-slot")).toBeNull();
    expect(window.localStorage.getItem("foreman.dashboard.manager.open")).toBe("false");
  });
});

/** Clearing the conversation is behind the three dots at the head of the bar. */
function askForNewConversation() {
  fireEvent.click(within(panel()).getByRole("button", { name: "More" }));
  fireEvent.click(within(panel()).getByRole("menuitem", { name: "Start a new conversation" }));
}

describe("You are on", () => {
  it("is named from the route", () => {
    const on = (path, loaded) => youAreOn(matchRoute(path).route, loaded);
    expect(on("/dashboard/projects/foreman")).toBe("Sprints");
    expect(on("/dashboard/projects/foreman/finished-sprints")).toBe("Finished sprints");
    expect(on("/dashboard/projects/foreman/backlog")).toBe("Backlog");
    expect(on("/dashboard/projects/foreman/activity")).toBe("Activity");
    expect(on("/dashboard/projects/foreman/settings")).toBe("Settings");
    expect(on("/dashboard/sprints/s/board", { sprint: { title: "Sprint 56: x" } })).toBe("Sprint 56: x");
    expect(on("/dashboard/tasks/t/checks")).toBeNull();
    expect(on("/dashboard/sprints/s")).toBeNull();
    expect(on("/dashboard")).toBeNull();
  });

  it("follows the page as the person moves, and the project is named", async () => {
    window.localStorage.setItem("foreman.dashboard.manager.open", "true");
    const routes = withManager({ ...projectRoutes(), ...sprintRoutes(), ...taskRoutes() });
    renderApp("/dashboard/projects/foreman", createFakeFetch(routes));
    expect(await within(panel()).findByText("You are on: Sprints")).toBeInTheDocument();
    expect(await within(panel()).findByText("Foreman")).toBeInTheDocument();

    fireEvent.click(await screen.findByRole("link", { name: /^Backlog/ }));
    expect(await within(panel()).findByText("You are on: Backlog")).toBeInTheDocument();
    // Back to the project, then to its Activity.
    fireEvent.click(await screen.findByRole("link", { name: "Sprints" }));
    fireEvent.click(await screen.findByRole("link", { name: "Activity" }));
    expect(await within(panel()).findByText("You are on: Activity")).toBeInTheDocument();
  });
});

describe("the conversation", () => {
  async function openAt(path, routes, history) {
    window.localStorage.setItem("foreman.dashboard.manager.open", "true");
    const fetchImpl = createFakeFetch(withManager(routes, history));
    renderApp(path, fetchImpl);
    await within(panel()).findByText(/You are on:/);
    return fetchImpl;
  }

  it("loads the history and offers earlier messages", async () => {
    const older = { turns: [turn("t0", "user", "An older question")], has_more: false };
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes(), {
      turns: [turn("t1", "user", "Plan the next sprint."), turn("t2", "assistant", "Done.", [{ name: "Bash" }, { name: "Bash" }])],
      has_more: true,
    });
    fetchImpl.routes["GET /api/v1/projects/foreman/meta/history?limit=30&before=t1"] = older;
    const thread = within(panel()).getByRole("log");
    expect(await within(thread).findByText("Plan the next sprint.")).toBeInTheDocument();
    expect(within(thread).getByText("Done.")).toBeInTheDocument();
    expect(within(thread).getByText("Ran Bash ×2.")).toBeInTheDocument();
    fireEvent.click(within(thread).getByRole("button", { name: "Earlier messages" }));
    expect(await within(thread).findByText("An older question")).toBeInTheDocument();
    expect(within(thread).queryByRole("button", { name: "Earlier messages" })).toBeNull();
  });

  const MARKED = "Do this:\n\n- first **bold** step\n- run `make`\n\n```\nmake all\n```";

  it("formats a finished reply and keeps a user's own message plain", async () => {
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes(), {
      turns: [turn("t1", "user", MARKED), turn("t2", "assistant", MARKED)],
      has_more: false,
    });
    const thread = within(panel()).getByRole("log");
    await within(thread).findAllByText(/Do this/);
    const [mine, reply] = thread.querySelectorAll(".manager__turn");
    expect(mine.querySelector("ul, pre, strong, code")).toBeNull();
    expect(mine.textContent).toContain("**bold**");
    expect(reply.querySelectorAll("li")).toHaveLength(2);
    expect(reply.querySelector("strong").textContent).toBe("bold");
    expect(reply.querySelector("li code").textContent).toBe("make");
    expect(reply.querySelector("pre").textContent).toBe("make all");
    expect(reply.textContent).not.toContain("**");
    expect(fetchImpl).toBeDefined();
  });

  it("keeps a streaming reply as text, then formats it when it ends", async () => {
    const stream = controlledStream();
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes());
    fetchImpl.routes[MESSAGE] = () => stream.response;
    fireEvent.change(within(panel()).getByRole("textbox", { name: "Message to the manager" }), { target: { value: "Go" } });
    fireEvent.click(within(panel()).getByRole("button", { name: "Send" }));
    const thread = within(panel()).getByRole("log");
    await stream.push({ type: "text_delta", text: "Steps:\n\n- one **bo" });
    await within(thread).findByText(/one \*\*bo/);
    expect(thread.querySelector("ul, strong")).toBeNull();
    await stream.push({ type: "text_delta", text: "ld**\n\n```\nx" });
    await stream.push({ type: "done", session_id: "s1" });
    await stream.end();
    await waitFor(() => expect(thread.querySelector(".manager__cursor")).toBeNull());
    expect(thread.querySelector("li strong").textContent).toBe("bold");
    expect(thread.querySelector("pre").textContent).toBe("x");
  });

  it("sends a message with the page, and the reply grows as it is written, with a cursor", async () => {
    const stream = controlledStream();
    const routes = sprintRoutes();
    const fetchImpl = await openAt("/dashboard/sprints/sprint-56", routes);
    fetchImpl.routes[MESSAGE] = () => stream.response;
    const box = within(panel()).getByRole("textbox", { name: "Message to the manager" });
    fireEvent.change(box, { target: { value: "Is this safe to merge?" } });
    fireEvent.click(within(panel()).getByRole("button", { name: "Send" }));

    const thread = within(panel()).getByRole("log");
    expect(await within(thread).findByText("Is this safe to merge?")).toBeInTheDocument();
    expect(box).toHaveValue("");
    const call = fetchImpl.calls.find((entry) => entry.method === "POST" && entry.url.endsWith("/meta/message"));
    expect(call.body).toEqual({
      message: "Is this safe to merge?",
      context: { page: "Sprint 56: engine truthfulness", sprint_id: "sprint-56" },
    });

    // Nothing yet but the cursor.
    expect(document.querySelector(".manager__cursor")).not.toBeNull();
    expect(thread).toHaveAttribute("aria-live", "off");
    await stream.push({ type: "text_delta", text: "It touches " });
    expect(await within(thread).findByText(/It touches/)).toBeInTheDocument();
    expect(within(thread).queryByText(/the engine/)).toBeNull();
    expect(within(panel()).getByRole("button", { name: "Replying" })).toBeDisabled();
    await stream.push({ type: "text_delta", text: "the engine only." });
    expect(await within(thread).findByText("It touches the engine only.")).toBeInTheDocument();
    expect(document.querySelector(".manager__cursor")).not.toBeNull();

    await stream.push({ type: "done", session_id: "s1" });
    await stream.end();
    await waitFor(() => expect(document.querySelector(".manager__cursor")).toBeNull());
    expect(thread).toHaveAttribute("aria-live", "polite");
    expect(within(panel()).getByRole("button", { name: "Send" })).toBeDisabled(); // empty draft
  });

  it("stops an active reply when Stop is clicked and marks it interrupted", async () => {
    const stream = controlledStream();
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes());
    fetchImpl.routes[MESSAGE] = () => stream.response;
    const box = within(panel()).getByRole("textbox", { name: "Message to the manager" });
    fireEvent.change(box, { target: { value: "Plan something" } });
    fireEvent.click(within(panel()).getByRole("button", { name: "Send" }));

    const thread = within(panel()).getByRole("log");
    await stream.push({ type: "text_delta", text: "Partial reply" });
    expect(await within(thread).findByText("Partial reply")).toBeInTheDocument();

    fireEvent.click(within(panel()).getByRole("button", { name: "Stop" }));
    expect(await within(thread).findByText("This reply was cut short.")).toBeInTheDocument();
    expect(within(panel()).getByRole("button", { name: "Send" })).toBeInTheDocument();
    expect(within(panel()).queryByRole("button", { name: "Stop" })).toBeNull();
  });

  it("sends with Enter and keeps a new line for Shift+Enter", async () => {
    const stream = controlledStream();
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes());
    fetchImpl.routes[MESSAGE] = () => stream.response;
    const box = within(panel()).getByRole("textbox", { name: "Message to the manager" });
    fireEvent.change(box, { target: { value: "Hello" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
    expect(fetchImpl.calls.some((entry) => entry.url.endsWith("/meta/message"))).toBe(false);
    fireEvent.keyDown(box, { key: "Enter" });
    expect(await within(panel()).findByText("Hello")).toBeInTheDocument();
    const call = fetchImpl.calls.find((entry) => entry.url.endsWith("/meta/message"));
    expect(call.body.context).toEqual({ page: "Sprints" });
    await stream.end();
  });

  it("shows a failed reply as a sentence with Retry, which sends the message again", async () => {
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes());
    const first = controlledStream();
    fetchImpl.routes[MESSAGE] = () => first.response;
    const box = within(panel()).getByRole("textbox", { name: "Message to the manager" });
    fireEvent.change(box, { target: { value: "Plan a sprint" } });
    fireEvent.click(within(panel()).getByRole("button", { name: "Send" }));
    await first.push({ type: "text_delta", text: "Let me look" });
    await first.push({ type: "error", message: "Claude Code CLI not found" });
    await first.end();

    const alert = await within(panel()).findByRole("alert");
    expect(alert).toHaveTextContent("Claude Code CLI not found.");
    expect(within(panel()).getByText("Let me look")).toBeInTheDocument();

    const second = controlledStream();
    fetchImpl.routes[MESSAGE] = () => second.response;
    fireEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    await second.push({ type: "text_delta", text: "Here is a plan." });
    await second.push({ type: "done", session_id: "s" });
    await second.end();
    expect(await within(panel()).findByText("Here is a plan.")).toBeInTheDocument();
    expect(within(panel()).queryByRole("alert")).toBeNull();
    expect(within(panel()).getAllByText("Plan a sprint")).toHaveLength(1);
    const sends = fetchImpl.calls.filter((entry) => entry.url.endsWith("/meta/message"));
    expect(sends.map((entry) => entry.body.message)).toEqual(["Plan a sprint", "Plan a sprint"]);
  });

  it("says why when the server refuses the message", async () => {
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes());
    fetchImpl.routes[MESSAGE] = reply(403, { error: "The manager is off for this dashboard", code: "forbidden" });
    fireEvent.change(within(panel()).getByRole("textbox", { name: "Message to the manager" }), { target: { value: "hi" } });
    fireEvent.click(within(panel()).getByRole("button", { name: "Send" }));
    expect(await within(panel()).findByRole("alert")).toHaveTextContent("The manager is off for this dashboard.");
    expect(within(panel()).getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("treats a reply that stops without finishing as a failure", async () => {
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes());
    const stream = controlledStream();
    fetchImpl.routes[MESSAGE] = () => stream.response;
    fireEvent.change(within(panel()).getByRole("textbox", { name: "Message to the manager" }), { target: { value: "hi" } });
    fireEvent.click(within(panel()).getByRole("button", { name: "Send" }));
    await stream.push({ type: "text_delta", text: "Half" });
    await stream.end();
    expect(await within(panel()).findByRole("alert")).toHaveTextContent("The reply stopped before it was finished.");
  });

  it("says when each message was sent, and the day where it changes", async () => {
    await openAt("/dashboard/projects/foreman", projectRoutes(), {
      turns: [
        { ...turn("t1", "user", "Plan the sprint."), created_at: "2026-11-11T10:00:00Z" },
        { ...turn("t2", "assistant", "Done."), created_at: "2026-11-11T10:05:00Z" },
        { ...turn("t3", "user", "And the next."), created_at: "2026-11-13T10:00:00Z" },
      ],
      has_more: false,
    });
    await within(panel()).findByText("And the next.");
    const times = [...panel().querySelectorAll(".manager__turn time")];
    expect(times.map((time) => time.getAttribute("datetime"))).toEqual([
      "2026-11-11T10:00:00Z",
      "2026-11-11T10:05:00Z",
      "2026-11-13T10:00:00Z",
    ]);
    times.forEach((time) => expect(time.textContent).toMatch(/^\d\d:\d\d$/));
    expect(panel().querySelectorAll(".manager__day")).toHaveLength(2);
  });

  it("clears the conversation only after a confirmation", async () => {
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes(), {
      turns: [turn("t1", "user", "Plan the next sprint."), turn("t2", "assistant", "Done.")],
      has_more: false,
    });
    fetchImpl.routes[SESSION] = { project_id: "foreman", cleared: true };
    await within(panel()).findByText("Done.");
    askForNewConversation();
    const dialog = screen.getByRole("dialog", { name: "Start a new conversation?" });
    expect(dialog).toHaveTextContent("2 messages");
    expect(fetchImpl.calls.some((entry) => entry.method === "DELETE")).toBe(false);

    fireEvent.click(within(dialog).getByRole("button", { name: "Keep it as it is" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(within(panel()).getByText("Done.")).toBeInTheDocument();

    askForNewConversation();
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Start a new conversation" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(fetchImpl.calls.filter((entry) => entry.method === "DELETE").map((entry) => entry.url)).toEqual([
      "/api/v1/projects/foreman/meta/session",
    ]);
    expect(within(panel()).queryByText("Done.")).toBeNull();
    expect(within(panel()).getByText("Ask about this project, or ask for a change.")).toBeInTheDocument();
  });

  it("shows a reply being written for a message sent elsewhere, and holds the composer until it ends", async () => {
    const fetchImpl = await openAt("/dashboard/projects/foreman", projectRoutes(), {
      turns: [turn("t1", "user", "Plan the first sprint."), turn("t2", "assistant", "Reading the spec", [{ name: "Read" }, { in_progress: true }])],
      has_more: false,
    });
    const thread = within(panel()).getByRole("log");
    expect(await within(thread).findByText("Reading the spec")).toBeInTheDocument();
    expect(within(thread).getByText("Ran Read.")).toBeInTheDocument();
    expect(document.querySelector(".manager__cursor")).not.toBeNull();
    expect(within(panel()).getByRole("button", { name: "Replying" })).toBeDisabled();
    expect(within(panel()).getByRole("button", { name: "More" })).toBeDisabled();

    // The reply ends; the side bar reads the conversation again and shows it.
    fetchImpl.routes[HISTORY] = {
      turns: [turn("t1", "user", "Plan the first sprint."), turn("t2", "assistant", "Here is the plan.", [{ name: "Read" }])],
      has_more: false,
    };
    expect(await within(thread).findByText("Here is the plan.", {}, { timeout: 8000 })).toBeInTheDocument();
    expect(document.querySelector(".manager__cursor")).toBeNull();
    expect(within(panel()).getByRole("button", { name: "Send" })).toBeInTheDocument();
  }, 15000);

  it("keeps a reply it has shown when an older reading of the conversation arrives after it", async () => {
    window.localStorage.setItem("foreman.dashboard.manager.open", "true");
    let answerFirstReading;
    const fetchImpl = createFakeFetch(withManager(projectRoutes()));
    // The first reading of the conversation is answered only after the reply has ended.
    fetchImpl.routes[HISTORY] = () => new Promise((resolve) => (answerFirstReading = resolve));
    fetchImpl.routes[MESSAGE] = () =>
      new Response(
        [{ type: "turn", message_id: "m1", reply_id: "r1" }, { type: "text_delta", text: "Quick answer." }, { type: "done" }]
          .map((line) => `${JSON.stringify(line)}\n`)
          .join(""),
        { status: 200, headers: { "Content-Type": "application/x-ndjson" } },
      );
    renderApp("/dashboard/projects/foreman", fetchImpl);
    const box = await within(panel()).findByRole("textbox", { name: "Message to the manager" });
    fireEvent.change(box, { target: { value: "Quick question" } });
    fireEvent.click(within(panel()).getByRole("button", { name: "Send" }));
    const thread = within(panel()).getByRole("log");
    // The reply is formatted as it ends, replacing the text shown while it arrived.
    await waitFor(() => expect(document.querySelector(".manager__cursor")).toBeNull());
    expect(await within(thread).findByText("Quick answer.")).toBeInTheDocument();

    await act(async () => answerFirstReading(reply(200, { turns: [], has_more: false })));
    expect(within(thread).getByText("Quick question")).toBeInTheDocument();
    expect(within(thread).getByText("Quick answer.")).toBeInTheDocument();
  });

  it("says that clearing declines the proposals still waiting", async () => {
    await openAt("/dashboard/projects/foreman", projectRoutes(), {
      turns: [turn("t1", "user", "Plan it."), turn("t2", "assistant", "Proposed.", [{ proposal_id: "prop-1" }])],
      has_more: false,
      waiting_proposals: 1,
    });
    await within(panel()).findByText("Proposed.");
    askForNewConversation();
    expect(screen.getByRole("dialog", { name: "Start a new conversation?" })).toHaveTextContent(
      "1 proposal still waiting for your answer is declined.",
    );
  });

  it("closes from the panel", async () => {
    await openAt("/dashboard/projects/foreman", projectRoutes());
    fireEvent.click(within(panel()).getByRole("button", { name: "Close" }));
    expect(document.querySelector(".manager-slot")).toBeNull();
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    // What was pressed is gone with the bar: the keyboard goes on from the toggle.
    expect(toggle()).toHaveFocus();
  });

  it("keeps points and numbers apart in a reply, and a number after a piece of code", async () => {
    await openAt("/dashboard/projects/foreman", projectRoutes(), {
      turns: [turn("t1", "assistant", "- a point\n\n1. first\n\n```\nmake\n```\n\n2. second")],
      has_more: false,
    });
    const thread = within(panel()).getByRole("log");
    await within(thread).findByText("a point");
    expect([...thread.querySelectorAll("ul, ol")].map((list) => `${list.tagName} ${list.textContent}`)).toEqual(["UL a point", "OL first", "OL second"]);
    expect(thread.querySelectorAll("ol")[1]).toHaveAttribute("start", "2");
  });
});

describe("the narrow layout", () => {
  it("covers the page where both do not fit", () => {
    expect(shellCss).toMatch(/\n\.manager-slot--over\s*\{[^}]*position: fixed;/);
    // Stretched between top and bottom, so the composer stays on the screen.
    expect(shellCss).toMatch(/\n\.manager-slot--over\s*\{[^}]*bottom: 0;/);
    expect(shellCss).toMatch(/\.manager-slot\s*\{[^}]*flex: 0 0 var\(--manager-width\);[^}]*align-self: stretch;/);
    // Beside the page, what is in the bar stays in the window and ends at its
    // bottom edge while the page is at its top, under the strip (its line included).
    expect(shellCss).toMatch(
      /\.manager-slot > \*\s*\{[^}]*position: sticky;[^}]*height: calc\(100vh - var\(--strip-height\)\);/,
    );
  });
});

// ── Proposals (ADR-0022) ─────────────────────────────────────────────────

const PROPOSAL_ID = "prop-1";
const PROPOSAL_URL = `GET /api/v1/proposals/${PROPOSAL_ID}`;
const CONFIRM_URL = `POST /api/v1/proposals/${PROPOSAL_ID}/confirm`;
const DECLINE_URL = `POST /api/v1/proposals/${PROPOSAL_ID}/decline`;

function proposal(fields = {}) {
  return {
    id: PROPOSAL_ID,
    project_id: "foreman",
    state: "proposed",
    proposed_by: "manager",
    reason: "The two fixes touch leasing; the JSON output can wait.",
    operations: [
      { kind: "plan_tasks", task_ids: ["task-a", "task-b"], new_sprint: { title: "Sprint 57" } },
      { kind: "send_back", task_id: "task-merge", guidance: "Report skipped tests too." },
    ],
    leaves: ["task-c"],
    names: {
      tasks: {
        "task-a": { key: "FOR-20", title: "Resume a stale agent step in place" },
        "task-b": { key: "FOR-21", title: "Check the lease fencing token on writes" },
        "task-c": { key: "FOR-22", title: "JSON output on the remaining read commands" },
        "task-merge": { key: "FOR-14", title: "Report the test result line" },
      },
      sprints: {},
    },
    created_at: "2026-11-12T10:00:00Z",
    decided_by: null,
    decided_at: null,
    outcome: null,
    ...fields,
  };
}

function card() {
  return within(panel()).getByText("Proposed change").closest(".proposal");
}

describe("a proposal in the conversation", () => {
  async function openWith(routes, history) {
    window.localStorage.setItem("foreman.dashboard.manager.open", "true");
    const fetchImpl = createFakeFetch(withManager(routes, history));
    renderApp("/dashboard/projects/foreman", fetchImpl);
    await within(panel()).findByText(/You are on:/);
    return fetchImpl;
  }

  const queueLoads = (fetchImpl) => fetchImpl.calls.filter((call) => `GET ${call.url}` === QUEUE_URL).length;

  it("arrives on the stream as a card saying what will be created, changed and left", async () => {
    const stream = controlledStream();
    const fetchImpl = await openWith({ ...projectRoutes(), [PROPOSAL_URL]: proposal() });
    fetchImpl.routes[MESSAGE] = () => stream.response;
    fireEvent.change(within(panel()).getByRole("textbox", { name: "Message to the manager" }), { target: { value: "Plan the next sprint." } });
    fireEvent.click(within(panel()).getByRole("button", { name: "Send" }));
    await stream.push({ type: "text_delta", text: "The two fixes fit one sprint." });
    await stream.push({ type: "proposal", proposal_id: PROPOSAL_ID });

    const proposed = await within(panel()).findByText("Proposed change");
    const box = within(proposed.closest(".proposal"));
    const terms = box.getAllByRole("term").map((node) => node.textContent);
    const what = box.getAllByRole("definition").map((node) => node.textContent);
    expect(terms).toEqual(["Create", "Plan in", "", "Send back", "Guidance", "Leave"]);
    expect(what).toEqual([
      "Sprint 57, planned",
      "Resume a stale agent step in place",
      "Check the lease fencing token on writes",
      "FOR-14 Report the test result line",
      "Report skipped tests too.",
      "JSON output on the remaining read commands",
    ]);
    expect(box.getAllByRole("definition").at(-1)).toHaveClass("proposal__what--quiet");
    expect(box.getByRole("button", { name: "Not now" })).toBeEnabled();
    expect(box.getByRole("button", { name: "Confirm" })).toHaveClass("button--primary");
    await stream.push({ type: "done", session_id: "s1" });
    await stream.end();
  });

  it("shows an answer with its question, and each finding by key and title", async () => {
    await openWith(
      {
        ...projectRoutes(),
        [PROPOSAL_URL]: proposal({
          operations: [
            { kind: "answer_question", task_id: "task-a", about: "work", option: 2, question_run_id: "run-1" },
            { kind: "accept_findings", finding_ids: ["finding-1", "finding-2"], title: "Mend the list" },
            { kind: "decline_findings", finding_ids: ["finding-3"], reason: "By design." },
          ],
          leaves: [],
          names: {
            tasks: { "task-a": { key: "FOR-20", title: "Resume a step", question: { question: "Which store holds it?", options: ["Postgres", "A file"], step: "develop" } } },
            sprints: {},
            findings: {
              "finding-1": { key: "FOR-F1", title: "The list is cut" },
              "finding-2": { key: "FOR-F2", title: "The list is not sorted" },
              "finding-3": { key: "FOR-F3", title: "The list is short" },
            },
          },
        }),
      },
      { turns: [turn("t2", "assistant", "Here it is.", [{ proposal_id: PROPOSAL_ID }])], has_more: false },
    );
    const box = within((await within(panel()).findByText("Proposed change")).closest(".proposal"));
    const terms = box.getAllByRole("term").map((node) => node.textContent);
    const what = box.getAllByRole("definition").map((node) => node.textContent);
    expect(terms.map((term, index) => [term, what[index]])).toEqual([
      ["Answer", "FOR-20 Resume a step"],
      ["Question", "Which store holds it?"],
      ["With", "Option 2: A file"],
      ["About", "how the work is done"],
      ["Accept", "FOR-F1 The list is cut"],
      ["", "FOR-F2 The list is not sorted"],
      ["Into", "a new fix task in the backlog"],
      ["Title", "Mend the list"],
      ["Decline", "FOR-F3 The list is short"],
      ["Why", "By design."],
    ]);
  });

  it("Confirm applies it, says so on the card, and reloads the page's data", async () => {
    const fetchImpl = await openWith(
      { ...projectRoutes(), [PROPOSAL_URL]: proposal() },
      { turns: [turn("t1", "user", "Plan it."), turn("t2", "assistant", "Here it is.", [{ name: "Bash" }, { proposal_id: PROPOSAL_ID }])], has_more: false },
    );
    fetchImpl.routes[CONFIRM_URL] = proposal({ state: "confirmed", decided_by: "ada", outcome: { sentence: "Applied 2 operations." } });
    await within(panel()).findByText("Proposed change");
    await waitFor(() => expect(queueLoads(fetchImpl)).toBeGreaterThan(0));
    const before = queueLoads(fetchImpl);

    fireEvent.click(within(card()).getByRole("button", { name: "Confirm" }));

    expect(await within(panel()).findByText("Confirmed by ada. Applied 2 operations.")).toBeInTheDocument();
    expect(fetchImpl.calls.filter((call) => call.method === "POST").map((call) => call.url)).toEqual([`/api/v1/proposals/${PROPOSAL_ID}/confirm`]);
    expect(within(card()).queryByRole("button", { name: "Confirm" })).toBeNull();
    expect(within(card()).getByText("Proposed change")).toBeInTheDocument();
    await waitFor(() => expect(queueLoads(fetchImpl)).toBeGreaterThan(before));
  });

  it("Not now declines it and says nothing was changed", async () => {
    const fetchImpl = await openWith(
      { ...projectRoutes(), [PROPOSAL_URL]: proposal() },
      { turns: [turn("t2", "assistant", "Here it is.", [{ proposal_id: PROPOSAL_ID }])], has_more: false },
    );
    fetchImpl.routes[DECLINE_URL] = proposal({ state: "declined", decided_by: "ada", outcome: { sentence: "Declined. Nothing was changed." } });
    await within(panel()).findByText("Proposed change");
    fireEvent.click(within(card()).getByRole("button", { name: "Not now" }));
    expect(await within(panel()).findByText("Declined by ada. Nothing was changed.")).toBeInTheDocument();
    expect(fetchImpl.calls.some((call) => call.url.endsWith("/confirm"))).toBe(false);
  });

  it("shows a refused confirmation with its sentence", async () => {
    const fetchImpl = await openWith(
      { ...projectRoutes(), [PROPOSAL_URL]: proposal() },
      { turns: [turn("t2", "assistant", "", [{ proposal_id: PROPOSAL_ID }])], has_more: false },
    );
    const sentence = "Operation 2 of 2 (send a task back with guidance) was refused: Task task-merge is done, not waiting for a user. Nothing was applied.";
    fetchImpl.routes[CONFIRM_URL] = proposal({ state: "failed", decided_by: "ada", outcome: { sentence, failed: { index: 1 } } });
    await within(panel()).findByText("Proposed change");
    fireEvent.click(within(card()).getByRole("button", { name: "Confirm" }));
    expect(await within(panel()).findByText(`Not applied. ${sentence}`)).toHaveClass("proposal__outcome--failed");
  });

  it("an API refusal is shown on the card and the proposal is read again", async () => {
    const fetchImpl = await openWith(
      { ...projectRoutes(), [PROPOSAL_URL]: proposal() },
      { turns: [turn("t2", "assistant", "", [{ proposal_id: PROPOSAL_ID }])], has_more: false },
    );
    fetchImpl.routes[CONFIRM_URL] = reply(400, { error: "Proposal prop-1 is already declined by grace.", code: "invalid_request" });
    await within(panel()).findByText("Proposed change");
    fetchImpl.routes[PROPOSAL_URL] = proposal({ state: "declined", decided_by: "grace" });
    fireEvent.click(within(card()).getByRole("button", { name: "Confirm" }));
    expect(await within(panel()).findByRole("alert")).toHaveTextContent("already declined by grace");
    expect(await within(panel()).findByText("Declined by grace. Nothing was changed.")).toBeInTheDocument();
  });

  it("a proposal from earlier in the conversation shows its final state", async () => {
    await openWith(
      { ...projectRoutes(), [PROPOSAL_URL]: proposal({ state: "confirmed", decided_by: "ada", outcome: { sentence: "Applied 2 operations." } }) },
      { turns: [turn("t2", "assistant", "Here it is.", [{ proposal_id: PROPOSAL_ID }])], has_more: false },
    );
    expect(await within(panel()).findByText("Confirmed by ada. Applied 2 operations.")).toBeInTheDocument();
    expect(within(card()).queryByRole("button")).toBeNull();
  });
});

describe("the overlay at narrow widths", () => {
  let matches;
  beforeEach(() => {
    matches = true;
    window.matchMedia = vi.fn((query) => ({
      matches: query === "(max-width: 960px)" && matches,
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }));
  });
  afterEach(() => {
    delete window.matchMedia;
  });

  async function openFromToggle() {
    renderApp("/dashboard/projects/foreman", createFakeFetch(withManager(projectRoutes())));
    const button = toggle();
    button.focus();
    fireEvent.click(button);
    await within(panel()).findByText(/You are on:/);
    return button;
  }

  it("takes focus, keeps Tab inside, and Escape closes it and gives focus back", async () => {
    const button = await openFromToggle();
    const region = screen.getByRole("dialog", { name: "Manager" });
    const box = within(region).getByRole("textbox", { name: "Message to the manager" });
    expect(box).toHaveFocus();

    const close = within(region).getByRole("button", { name: "Close" });
    const focusable = Array.from(region.querySelectorAll("button:not([disabled]), textarea:not([disabled])"));
    const last = focusable[focusable.length - 1];
    last.focus();
    fireEvent.keyDown(last, { key: "Tab" });
    expect(close).toHaveFocus();
    fireEvent.keyDown(close, { key: "Tab", shiftKey: true });
    expect(last).toHaveFocus();

    fireEvent.keyDown(box, { key: "Escape" });
    expect(document.querySelector(".manager-slot")).toBeNull();
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(button).toHaveFocus();
  });

  it("beside the page it is not a dialog and Escape leaves it open", async () => {
    matches = false;
    await openFromToggle();
    expect(screen.queryByRole("dialog", { name: "Manager" })).toBeNull();
    fireEvent.keyDown(within(panel()).getByRole("textbox", { name: "Message to the manager" }), { key: "Escape" });
    expect(panel()).toBeInTheDocument();
  });
});
