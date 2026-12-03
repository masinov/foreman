import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp } from "../../testing/fakeApi";
import { TASK_ID, TASK_URL, taskDetail, taskRoutes } from "../../testing/taskFixture";

const BASE = `/dashboard/tasks/${TASK_ID}`;
const PATCH_URL = `/api/v1/tasks/${TASK_ID}`;
const TITLE = "Make the test step report what happened";

const patches = (fetchImpl) => fetchImpl.calls.filter((call) => call.method === "PATCH" && call.url === PATCH_URL);
const reads = (fetchImpl) => fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === TASK_URL).length;

async function renderTask(task) {
  const routes = taskRoutes({ task });
  routes[`PATCH ${PATCH_URL}`] = { ok: true };
  const fetchImpl = createFakeFetch(routes);
  renderApp(BASE, fetchImpl);
  await screen.findByRole("heading", { level: 1, name: TITLE });
  return fetchImpl;
}

/** Someone else changed the task: the page reads it again when it is shown. */
async function changedElsewhere(fetchImpl, task) {
  const before = reads(fetchImpl);
  fetchImpl.routes[TASK_URL] = task;
  fireEvent(document, new Event("visibilitychange"));
  await waitFor(() => expect(reads(fetchImpl)).toBeGreaterThan(before));
}

describe("Edit task under a background refresh", () => {
  it("does not send back a field that was changed elsewhere while the dialog was open", async () => {
    const fetchImpl = await renderTask(taskDetail());
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("dialog", { name: "Edit task" });
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "A sharper title" } });

    await changedElsewhere(fetchImpl, taskDetail({ description: "Rewritten by someone else" }));
    await waitFor(() => expect(within(dialog).getByLabelText("Description")).toHaveValue("Rewritten by someone else"));
    expect(within(dialog).getByLabelText("Title")).toHaveValue("A sharper title");

    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(patches(fetchImpl)).toHaveLength(1));
    expect(patches(fetchImpl)[0].body).toEqual({ title: "A sharper title" });
  });

  it("shows a field changed both here and elsewhere before saving, and saves on the second click", async () => {
    const fetchImpl = await renderTask(taskDetail());
    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const dialog = screen.getByRole("dialog", { name: "Edit task" });
    fireEvent.change(within(dialog).getByLabelText("Title"), { target: { value: "My title" } });

    await changedElsewhere(fetchImpl, taskDetail({ title: "Their title" }));

    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(/Changed elsewhere while you were editing \(title\)/);
    expect(patches(fetchImpl)).toHaveLength(0);
    expect(within(dialog).getByLabelText("Title")).toHaveValue("My title");

    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));
    await waitFor(() => expect(patches(fetchImpl)).toHaveLength(1));
    expect(patches(fetchImpl)[0].body).toEqual({ title: "My title" });
  });
});

describe("Overrides under a background refresh", () => {
  async function overrides(task) {
    const fetchImpl = await renderTask(task);
    const section = (await screen.findByRole("heading", { name: "Overrides for this task" })).closest("section");
    await within(section).findByLabelText("Who decides merge approval");
    await within(within(section).getByLabelText("Model for develop")).findByRole("option", { name: "claude-opus-5-5" });
    return { fetchImpl, section };
  }

  it("does not send back an override that was changed elsewhere while it was edited", async () => {
    const { fetchImpl, section } = await overrides(taskDetail());
    fireEvent.change(within(section).getByLabelText("Who decides merge approval"), { target: { value: "auto" } });

    await changedElsewhere(fetchImpl, taskDetail({ executor_overrides: { models: { develop: "claude-opus-5-5" } } }));
    await waitFor(() => expect(within(section).getByLabelText("Model for develop")).toHaveValue("claude-opus-5-5"));
    expect(within(section).getByLabelText("Who decides merge approval")).toHaveValue("auto");

    fireEvent.click(within(section).getByRole("button", { name: "Save overrides" }));
    await waitFor(() => expect(patches(fetchImpl)).toHaveLength(1));
    // What someone else set stays as it is on the server; only the edited field is added.
    expect(patches(fetchImpl)[0].body).toEqual({
      executor_overrides: { models: { develop: "claude-opus-5-5" }, policy: { merge_approval: "auto" } },
    });
  });

  it("shows an override changed both here and elsewhere before saving, and saves on the second click", async () => {
    const { fetchImpl, section } = await overrides(taskDetail());
    fireEvent.change(within(section).getByLabelText("Model for develop"), { target: { value: "claude-sonnet-5-5" } });

    await changedElsewhere(fetchImpl, taskDetail({ executor_overrides: { models: { develop: "claude-opus-5-5" } } }));

    fireEvent.click(within(section).getByRole("button", { name: "Save overrides" }));
    expect(await within(section).findByRole("alert")).toHaveTextContent(/changed elsewhere while you were editing \(develop\)/);
    expect(patches(fetchImpl)).toHaveLength(0);
    expect(within(section).getByLabelText("Model for develop")).toHaveValue("claude-sonnet-5-5");

    fireEvent.click(within(section).getByRole("button", { name: "Save overrides" }));
    await waitFor(() => expect(patches(fetchImpl)).toHaveLength(1));
    expect(patches(fetchImpl)[0].body).toEqual({ executor_overrides: { models: { develop: "claude-sonnet-5-5" } } });
  });
});
