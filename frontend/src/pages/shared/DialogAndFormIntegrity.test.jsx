import React, { useState } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import { ApiProvider } from "../../api/ApiProvider";
import { RouterProvider } from "../../app/router";
import { createFakeFetch, renderApp, testClient } from "../../testing/fakeApi";
import { SAVE_URL, SETTINGS_URL, settingsPayload, settingsRoutes } from "../../testing/settingsFixture";
import { workspacePayload } from "../../testing/workspaceFixture";
import { Dialog } from "../../ui/Dialog";
import { ToastProvider } from "../../ui/Toast";
import { WorkMenu } from "./WorkMenu";

describe("Dialog scroll lock and keyboard focus recovery", () => {
  function TwoDialogs() {
    const [outer, setOuter] = useState(true);
    const [inner, setInner] = useState(false);
    return (
      <>
        <button type="button" onClick={() => setInner(true)}>
          Ask
        </button>
        <button
          type="button"
          onClick={() => {
            setInner(false);
            setOuter(false);
          }}
        >
          Confirm both
        </button>
        <Dialog open={outer} title="Role" onClose={() => setOuter(false)}>
          <p>Form</p>
        </Dialog>
        <Dialog open={inner} title="Remove this role" onClose={() => setInner(false)}>
          <p>Sure?</p>
        </Dialog>
      </>
    );
  }

  it("restores page scrolling when stacked dialogs close together", () => {
    document.body.style.overflow = "";
    render(<TwoDialogs />);
    fireEvent.click(screen.getByText("Ask", { selector: "button" }));
    expect(document.body.style.overflow).toBe("hidden");
    act(() => {
      screen.getByText("Confirm both", { selector: "button" }).click();
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.body.style.overflow).toBe("");
  });

  it("returns keyboard focus and Escape handling to the dialog after a refused busy submit", () => {
    function BusyDialog() {
      const [open, setOpen] = useState(true);
      const [busy, setBusy] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setBusy(false)}>
            Finish busy
          </button>
          <Dialog open={open} title="Busy form" onClose={() => setOpen(false)} busy={busy}>
            <button type="button" disabled={busy} onClick={() => setBusy(true)}>
              Submit
            </button>
          </Dialog>
        </>
      );
    }
    render(<BusyDialog />);
    const submit = screen.getByRole("button", { name: "Submit" });
    submit.focus();
    fireEvent.click(submit);
    // Simulate browser dropping focus to body when the submit button becomes disabled.
    document.body.focus();
    fireEvent.click(screen.getByRole("button", { name: "Finish busy" }));
    expect(screen.getByRole("dialog", { name: "Busy form" }).contains(document.activeElement)).toBe(true);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

describe("WorkMenu active sprint scope and non-danger Stop", () => {
  it("names the active sprint when viewing another sprint's page, and keeps Stop non-danger", async () => {
    window.history.replaceState({}, "", "/dashboard/sprints/sprint-57");
    const fetchImpl = createFakeFetch({ "GET /api/v1/workspace": workspacePayload() });
    render(
      <ApiProvider client={testClient(fetchImpl)}>
        <RouterProvider browser={window}>
          <ToastProvider>
            <WorkMenu projectId="foreman" />
          </ToastProvider>
        </RouterProvider>
      </ApiProvider>,
    );
    const trigger = await screen.findByRole("button", { name: /^Work:/ });
    fireEvent.click(trigger);
    const stopItem = await screen.findByRole("menuitem", { name: "Stop" });
    expect(stopItem).not.toHaveClass("menu__item--danger");
    expect(screen.getByText(/Active sprint: Sprint 56: engine truthfulness/)).toBeInTheDocument();
  });

  it("hides Stop when a blocked sprint is already stopping", async () => {
    window.history.replaceState({}, "", "/dashboard/sprints/sprint-56");
    const ws = workspacePayload();
    ws.projects[0].work = {
      state: "blocked",
      scope: "sprint",
      reason: "freeze",
      step_running: true,
      stopping: true,
      paused: 1,
      unfinished: 1,
    };
    const fetchImpl = createFakeFetch({ "GET /api/v1/workspace": ws });
    render(
      <ApiProvider client={testClient(fetchImpl)}>
        <RouterProvider browser={window}>
          <ToastProvider>
            <WorkMenu projectId="foreman" />
          </ToastProvider>
        </RouterProvider>
      </ApiProvider>,
    );
    const trigger = await screen.findByRole("button", { name: /^Work:/ });
    fireEvent.click(trigger);
    expect(await screen.findByRole("menuitem", { name: "Unblock" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Stop" })).toBeNull();
  });
});

describe("General settings under a background refresh", () => {
  it("does not overwrite a setting someone else changed while the form was being edited", async () => {
    const routes = settingsRoutes();
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard/projects/foreman/settings", fetchImpl);
    await screen.findByLabelText("Spend per sprint");
    expect(screen.getByLabelText("Attempts at one step")).toHaveValue("5");

    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "42" } });
    const reads = () => fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === SETTINGS_URL).length;
    const before = reads();
    fetchImpl.routes[SETTINGS_URL] = settingsPayload({ max_step_visits: 11 });
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
    await waitFor(() => expect(screen.getByLabelText("Attempts at one step")).toHaveValue("11"));
    expect(screen.getByLabelText("Spend per task")).toHaveValue("42");

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(fetchImpl.calls.some((call) => `${call.method} ${call.url}` === SAVE_URL)).toBe(true));
    const save = fetchImpl.calls.find((call) => `${call.method} ${call.url}` === SAVE_URL);
    expect(save.body.settings).toEqual({ cost_limit_per_task_usd: 42 });
  });

  it("warns before overwriting a setting edited both locally and elsewhere", async () => {
    const routes = settingsRoutes();
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard/projects/foreman/settings", fetchImpl);
    await screen.findByLabelText("Spend per sprint");

    fireEvent.change(screen.getByLabelText("Spend per task"), { target: { value: "42" } });
    const reads = () => fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === SETTINGS_URL).length;
    const before = reads();
    fetchImpl.routes[SETTINGS_URL] = settingsPayload({ cost_limit_per_task_usd: 99 });
    fireEvent(document, new Event("visibilitychange"));
    await waitFor(() => expect(reads()).toBeGreaterThan(before));

    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Changed elsewhere while you were editing/);
    expect(fetchImpl.calls.some((call) => `${call.method} ${call.url}` === SAVE_URL)).toBe(false);

    // Second click confirms the overwrite.
    fetchImpl.routes[SAVE_URL] = settingsPayload({ cost_limit_per_task_usd: 42 });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(fetchImpl.calls.some((call) => `${call.method} ${call.url}` === SAVE_URL)).toBe(true));
    const save = fetchImpl.calls.find((call) => `${call.method} ${call.url}` === SAVE_URL);
    expect(save.body.settings).toEqual({ cost_limit_per_task_usd: 42 });
  });
});

describe("Edit sprint dialog partial saves", () => {
  it("sends only the changed field so a goal updated elsewhere is not overwritten", async () => {
    const ws = workspacePayload();
    const routes = {
      "GET /api/v1/workspace": ws,
      "GET /api/v1/sprints/sprint-56": {
        id: "sprint-56",
        project_id: "foreman",
        title: "Sprint 56",
        goal: "Original goal",
        status: "active",
        work: ws.projects[0].work,
        task_counts: { todo: 1, in_progress: 0, blocked: 0, done: 0, cancelled: 0 },
        totals: {},
      },
      "GET /api/v1/sprints/sprint-56/tasks": { tasks: [] },
      "PATCH /api/v1/sprints/sprint-56": { id: "sprint-56" },
    };
    const fetchImpl = createFakeFetch(routes);
    renderApp("/dashboard/sprints/sprint-56", fetchImpl);
    await screen.findByRole("heading", { name: "Sprint 56" });
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Edit sprint" }));
    const dialog = screen.getByRole("dialog", { name: "Edit sprint" });
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "Sprint 56 renamed" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(fetchImpl.calls.some((call) => call.method === "PATCH")).toBe(true));
    expect(fetchImpl.calls.find((call) => call.method === "PATCH").body).toEqual({ title: "Sprint 56 renamed" });
  });
});
