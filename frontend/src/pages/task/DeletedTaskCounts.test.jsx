import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp } from "../../testing/fakeApi";
import { SPRINT_URL, sprintPayload } from "../../testing/sprintFixture";
import { TASK_ID, taskDetail, taskRoutes } from "../../testing/taskFixture";

describe("the sprint's task count right after a task is deleted", () => {
  it("does not show the count from before the delete while the sprint is read again", async () => {
    const routes = taskRoutes({ task: taskDetail({ status: "todo" }) });
    routes[`DELETE /api/v1/tasks/${TASK_ID}`] = { ok: "deleted" };
    const fetchImpl = createFakeFetch(routes);
    renderApp(`/dashboard/tasks/${TASK_ID}`, fetchImpl);
    // The task page reads the sprint for its path.
    await within(await screen.findByRole("navigation", { name: "Where you are" })).findByRole("link", { name: /^Sprint 56/ });
    await waitFor(() => expect(fetchImpl.calls.some((call) => call.url === "/api/v1/sprints/sprint-56")).toBe(true));

    // After the delete, the sprint is read again and the API is slow to answer.
    const before = sprintPayload();
    const after = sprintPayload({ task_counts: { ...before.task_counts, todo: 1, total: 4 } });
    const pending = [];
    fetchImpl.routes[SPRINT_URL] = () => new Promise((resolve) => pending.push(resolve));

    fireEvent.click(screen.getByRole("button", { name: "More" }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete this task" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete task" }));
    await waitFor(() => expect(window.location.pathname).toBe("/dashboard/sprints/sprint-56"));
    await waitFor(() => expect(pending.length).toBeGreaterThan(0));

    // The old figure ("1 of 5") is not shown as if it were current.
    expect(screen.queryByText(/^1 of 5$/)).toBeNull();
    pending.forEach((resolve) => resolve(after));
    expect(await screen.findByText(/^1 of 4$/)).toBeInTheDocument();
  });
});
