import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { ROUTES } from "./routes";
import { RebuildingPage } from "../pages/status/RebuildingPage";

import { createFakeFetch, renderApp, reply } from "../testing/fakeApi";
import { workspaceRoutes } from "../testing/workspaceFixture";
import { settingsRoutes } from "../testing/settingsFixture";
import { sprintRoutes, SPRINT_URL } from "../testing/sprintFixture";
import { taskRoutes, TASK_ID } from "../testing/taskFixture";

function goBack() {
  return act(async () => {
    window.history.back();
    await new Promise((resolve) => window.addEventListener("popstate", resolve, { once: true }));
  });
}

describe("App routing and shell", () => {
  it("renders the workspace with the word, the breadcrumb and no manager", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    const banner = screen.getByRole("banner");
    expect(within(banner).getByRole("link", { name: "Foreman" })).toHaveAttribute("href", "/dashboard");
    const crumbs = within(banner).getByRole("navigation", { name: "Breadcrumb" });
    // The wordmark is the one link to the workspace; the breadcrumb is empty here.
    expect(within(crumbs).queryAllByRole("listitem")).toHaveLength(0);
    expect(await within(banner).findByRole("button", { name: /^You: Ada Lovelace/ })).toBeInTheDocument();
    expect(document.querySelector(".manager-slot")).toBeNull();
    expect(within(banner).queryByRole("button", { name: "Manager" })).toBeNull();
    expect(await screen.findByText("FOR-14")).toBeInTheDocument();
    expect(document.title).toBe("Workspace · Foreman");
  });

  it("renders the shared not-built page naming the commands that do the job, and no link away", () => {
    const route = ROUTES.find((entry) => entry.name === "task");
    render(<RebuildingPage route={route} params={{ taskId: "t1" }} />);
    expect(screen.getByRole("heading", { name: "This page is not built yet" })).toBeInTheDocument();
    const commands = screen.getByRole("list", { name: "Commands" });
    expect(within(commands).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "foreman task show t1",
      "foreman approve t1",
      "foreman deny t1",
    ]);
    const page = document.querySelector(".status-page");
    expect(within(page).queryAllByRole("link")).toHaveLength(0);
    expect(page.innerHTML).not.toMatch(/legacy|previous dashboard/i);
  });

  it("puts project settings below the project in the breadcrumb", async () => {
    renderApp("/dashboard/projects/foreman/settings/workflow", createFakeFetch(settingsRoutes()));
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(await within(crumbs).findByRole("link", { name: /^Foreman/ })).toHaveAttribute("href", "/dashboard/projects/foreman");
    expect(within(crumbs).getByText("Settings")).toHaveAttribute("aria-current", "page");
  });

  it("switches project from the breadcrumb, with what waits in each", async () => {
    renderApp("/dashboard/projects/other/activity", createFakeFetch(workspaceRoutes()));
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    const switcher = await within(crumbs).findByRole("button", { name: "Other project" });
    // A tab is not a place: the breadcrumb is the project alone.
    expect(within(crumbs).queryByText("Activity")).toBeNull();
    expect(switcher).toHaveAttribute("aria-haspopup", "menu");
    fireEvent.click(switcher);
    const menu = screen.getByRole("menu", { name: "Projects" });
    expect(within(menu).getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Foreman2", "Other project"]);
    expect(within(menu).getByRole("menuitem", { name: "Other project" })).toHaveFocus();
    fireEvent.keyDown(menu, { key: "ArrowUp" });
    const foreman = within(menu).getByRole("menuitem", { name: /Foreman/ });
    expect(foreman).toHaveFocus();
    expect(foreman).toHaveAttribute("href", "/dashboard/projects/foreman");
    fireEvent.click(foreman);
    expect(window.location.pathname).toBe("/dashboard/projects/foreman");
    expect(await within(crumbs).findByRole("button", { name: "Foreman 2 need you" })).toBeInTheDocument();
  });

  it("renders not-found at the old legacy address", () => {
    renderApp("/dashboard/legacy");
    expect(screen.getByRole("heading", { name: "Nothing is at this address" })).toBeInTheDocument();
    expect(within(document.querySelector(".status-page")).queryAllByRole("link", { name: /dashboard/i })).toHaveLength(0);
  });

  it("renders not-found for an unknown path", () => {
    renderApp("/dashboard/what");
    expect(screen.getByRole("heading", { name: "Nothing is at this address" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go to the workspace" })).toHaveAttribute("href", "/dashboard");
  });

  it("follows a link without a page load, and back returns", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    const link = await screen.findByRole("link", { name: "Make the test step report what happened" });
    expect(link.tagName).toBe("A");

    fireEvent.click(link);
    expect(window.location.pathname).toBe("/dashboard/tasks/task-merge");
    expect(await screen.findByRole("heading", { name: "This task could not be shown" })).toBeInTheDocument();

    await goBack();
    expect(window.location.pathname).toBe("/dashboard");
    await waitFor(() => expect(screen.getByRole("region", { name: /Needs you/ })).toBeInTheDocument());
  });

  it("leaves a modified click to the browser", async () => {
    renderApp("/dashboard/settings", createFakeFetch(workspaceRoutes()));
    const link = within(screen.getByRole("banner")).getByRole("link", { name: "Foreman" });
    let preventedByApp = null;
    // Runs after the application's handler; stops jsdom from attempting a real page load.
    const observe = (event) => {
      preventedByApp = event.defaultPrevented;
      event.preventDefault();
    };
    window.addEventListener("click", observe, { once: true });
    link.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, button: 0, ctrlKey: true }));
    expect(preventedByApp).toBe(false);
    expect(window.location.pathname).toBe("/dashboard/settings");
  });

  it("sets contextual document titles for project, settings, sprint, and task routes", async () => {
    renderApp("/dashboard/projects/foreman", createFakeFetch(workspaceRoutes()));
    await screen.findByRole("heading", { level: 1, name: "Foreman" });
    await waitFor(() => expect(document.title).toBe("Foreman, Sprints · Foreman"));

    renderApp("/dashboard/projects/foreman/settings/workflow", createFakeFetch(settingsRoutes()));
    await waitFor(() => expect(document.title).toBe("Foreman settings, Workflow · Foreman"));

    renderApp("/dashboard/sprints/sprint-56", createFakeFetch(sprintRoutes()));
    await waitFor(() => expect(document.title).toBe("Sprint 56: engine truthfulness · Foreman"));

    renderApp(`/dashboard/tasks/${TASK_ID}`, createFakeFetch(taskRoutes()));
    await waitFor(() => expect(document.title).toBe("FOR-14 Make the test step report what happened · Foreman"));
  });

  it("omits empty breadcrumb items while sprint and project labels are still loading", async () => {
    let resolveSprint;
    const sprintPromise = new Promise((resolve) => (resolveSprint = resolve));
    const routes = {
      ...sprintRoutes(),
      [SPRINT_URL]: () => sprintPromise,
    };
    renderApp("/dashboard/sprints/sprint-56", createFakeFetch(routes));
    const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(within(crumbs).queryAllByRole("listitem")).toHaveLength(0);

    await act(async () => resolveSprint(reply(200, sprintRoutes()[SPRINT_URL])));
    await waitFor(() => expect(within(crumbs).getAllByRole("listitem")).toHaveLength(2));
  });
});

describe("signing in", () => {
  const refusal = () => reply(401, { error: "Sign in to use the dashboard.", code: "unauthorized" });
  const SIGN_IN = "POST /api/v1/auth/sign-in";

  /** A server where nobody is signed in until the right login and password arrive. */
  function signedOutRoutes() {
    const open = workspaceRoutes();
    const state = { signedIn: false };
    const routes = {};
    for (const [key, answer] of Object.entries(open)) routes[key] = () => (state.signedIn ? answer : refusal());
    routes[SIGN_IN] = ({ init }) => {
      const { login, password } = JSON.parse(init.body);
      if (login !== "ada" || password !== " s3cret pass ") {
        return reply(401, { error: "The login or the password is wrong.", code: "unauthorized" });
      }
      state.signedIn = true;
      return open["GET /api/v1/session"];
    };
    return routes;
  }

  function fill(login, password) {
    fireEvent.change(screen.getByLabelText(/^Login/), { target: { value: login } });
    fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: password } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
  }

  it("asks for a login and a password when nobody is signed in, and shows the dashboard once they are right", async () => {
    const fetchImpl = createFakeFetch(signedOutRoutes());
    renderApp("/dashboard", fetchImpl);

    expect(await screen.findByRole("heading", { level: 1, name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).toBeNull();
    // A page of its own: the wordmark above one panel, no bar, and the one
    // thing to do as the page's filled button.
    expect(screen.queryByRole("banner")).toBeNull();
    expect(document.querySelector(".signed-out__brand")).toHaveTextContent("Foreman");
    expect(screen.getByRole("button", { name: "Sign in" })).toHaveClass("button--gold", "sign-in__submit");
    expect(screen.getByText(/^An administrator makes your account/)).toHaveClass("signed-out__foot");
    expect(screen.getByLabelText(/^Login/)).toHaveAttribute("autocomplete", "username");
    expect(screen.getByLabelText(/^Password/)).toHaveAttribute("autocomplete", "current-password");
    expect(
      screen.getByText("An administrator makes your account and gives you a link to set your password."),
    ).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/token/i);

    // Nothing is sent until both are filled in.
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(screen.getByText("Enter your login.")).toBeInTheDocument();
    expect(screen.getByText("Enter your password.")).toBeInTheDocument();
    expect(fetchImpl.calls.some((call) => call.method === "POST")).toBe(false);

    // A refusal shows the server's sentence and the page stays.
    fill("ada", "wrong");
    expect(await screen.findByRole("alert")).toHaveTextContent("The login or the password is wrong.");
    expect(screen.getByRole("heading", { level: 1, name: "Sign in" })).toBeInTheDocument();

    // The login is trimmed, the password is sent as typed; the data is read again.
    fill(" ada ", " s3cret pass ");
    expect(await screen.findByRole("region", { name: /Needs you/ })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Sign in" })).toBeNull();
    const index = fetchImpl.calls.findLastIndex((call) => call.url === "/api/v1/auth/sign-in");
    expect(fetchImpl.calls[index].body).toEqual({ login: "ada", password: " s3cret pass " });
    expect(fetchImpl.headers[index]["X-Foreman-Csrf"]).toBe("1");
    expect(fetchImpl.headers.some((headers) => "Authorization" in headers)).toBe(false);
    expect(window.localStorage.getItem("foreman.dashboard.token")).toBeNull();
  });

  it("shows the server's sentence after too many wrong attempts", async () => {
    const routes = signedOutRoutes();
    routes[SIGN_IN] = reply(401, { error: "Too many wrong attempts. Try again in 15 minutes.", code: "unauthorized" });
    renderApp("/dashboard", createFakeFetch(routes));
    await screen.findByRole("heading", { level: 1, name: "Sign in" });
    fill("ada", "whatever it is");
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many wrong attempts. Try again in 15 minutes.");
  });

  it("asks again when the session ends while the dashboard is open", async () => {
    const routes = workspaceRoutes();
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard", fetchImpl);
    await screen.findByRole("region", { name: /Needs you/ });
    for (const key of Object.keys(routes)) routes[key] = refusal;
    fireEvent.click(await within(screen.getByRole("banner")).findByRole("button", { name: /^You: Ada Lovelace/ }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Workspace settings" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Sign in" })).toBeInTheDocument();
  });

  it("does not ask when somebody is signed in", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    await screen.findByRole("region", { name: /Needs you/ });
    expect(screen.queryByRole("heading", { name: "Sign in" })).toBeNull();
  });
});

describe("staying current", () => {
  afterEach(() => vi.useRealTimers());

  const reads = (fetchImpl, url) => fetchImpl.calls.filter((call) => call.method === "GET" && call.url === url).length;
  const event = (id, type) => ({ type: "event", event: { id, event_type: type, task_id: "t" } });

  it("reads a project page again when its stream says something changed, once per burst", async () => {
    const fetchImpl = createFakeFetch(workspaceRoutes());
    renderApp("/dashboard/projects/foreman", fetchImpl);
    await screen.findByRole("heading", { level: 1, name: "Foreman" });
    const source = fetchImpl.EventSource.sources.find((entry) => entry.url === "/api/v1/projects/foreman/stream");
    expect(source).toBeDefined();
    const before = reads(fetchImpl, "/api/v1/workspace");

    vi.useFakeTimers();
    // The first events are the replay of what the page has just read.
    act(() => source.emit(event("e1", "workflow.step_completed")));
    await act(() => vi.advanceTimersByTimeAsync(1600));
    expect(reads(fetchImpl, "/api/v1/workspace")).toBe(before);

    // What an agent, test run, or command step prints changes nothing the page shows.
    act(() => {
      source.emit(event("e2", "agent.raw_output"));
      source.emit(event("e2b", "engine.test_output"));
      source.emit(event("e2c", "engine.command_output"));
    });
    await act(() => vi.advanceTimersByTimeAsync(1000));
    expect(reads(fetchImpl, "/api/v1/workspace")).toBe(before);

    // A burst of real changes is one reload.
    act(() => {
      source.emit(event("e3", "workflow.step_completed"));
      source.emit(event("e4", "workflow.transition"));
      source.emit(event("e5", "workflow.step_started"));
    });
    await act(() => vi.advanceTimersByTimeAsync(500));
    const after = reads(fetchImpl, "/api/v1/workspace");
    expect(after).toBeGreaterThan(before);
    // One reload for the burst, not one per event.
    await act(() => vi.advanceTimersByTimeAsync(3000));
    expect(reads(fetchImpl, "/api/v1/workspace")).toBe(after);
  });

  it("reads the workspace again on a slow timer and follows no stream there", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fetchImpl = createFakeFetch(workspaceRoutes());
    renderApp("/dashboard", fetchImpl);
    await screen.findByRole("region", { name: /Needs you/ });
    expect(fetchImpl.EventSource.sources).toHaveLength(0);
    const before = reads(fetchImpl, "/api/v1/workspace");
    await act(() => vi.advanceTimersByTimeAsync(20500));
    expect(reads(fetchImpl, "/api/v1/workspace")).toBeGreaterThan(before);
  });
});
