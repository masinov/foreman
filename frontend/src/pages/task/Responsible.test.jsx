import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { MEMBERS_URL, membersPayload } from "../../testing/accessFixture";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { TASK_ID, TASK_URL, taskDetail, taskRoutes } from "../../testing/taskFixture";
import { MEMBER_SESSION, workspacePayloadAs } from "../../testing/workspaceFixture";

const TITLE = "Make the test step report what happened";
const PUT = `PUT /api/v1/tasks/${TASK_ID}/responsible`;
const ADA = { id: "person-ada", login: "ada", name: "Ada Lovelace" };
const ANA = { id: "person-ana", login: "ana", name: "Ana Example" };

/** The task page as an administrator sees it, or as `role` ("owner" or "member") signed in as ana. */
function routesAs(role, responsible) {
  const routes = taskRoutes({ task: taskDetail({ responsible }) });
  routes[`GET ${MEMBERS_URL}`] = membersPayload({ yourRole: role });
  if (role !== "administrator") {
    routes["GET /api/v1/session"] = MEMBER_SESSION;
    routes["GET /api/v1/workspace"] = workspacePayloadAs(role);
  }
  return routes;
}

async function renderTask(routes) {
  const fetchImpl = createFakeFetch(routes);
  renderApp(`/dashboard/tasks/${TASK_ID}`, fetchImpl);
  await screen.findByRole("heading", { level: 1, name: TITLE });
  // The engine arrives with the workspace, which says what the person is in the project.
  await screen.findByRole("button", { name: "Project: Foreman. Change project" });
  const row = screen.getByText("Responsible", { selector: "dt" }).closest("div");
  return { fetchImpl, row };
}

const puts = (fetchImpl) => fetchImpl.calls.filter((call) => call.method === "PUT").map((call) => call.body);

describe("the task's responsible person", () => {
  it("is shown by name and login, or as the project's owners when nobody is named", async () => {
    const named = await renderTask(routesAs("administrator", ANA));
    expect(named.row).toHaveTextContent("Ana Example (ana)");
  });

  it("is the project's owners when nobody is named", async () => {
    const { row } = await renderTask(routesAs("administrator", null));
    expect(row).toHaveTextContent("The project's owners");
  });

  it("is changed by an owner to anyone of the project, and the task is read again", async () => {
    const routes = routesAs("owner", null);
    routes[PUT] = () => {
      routes[TASK_URL] = taskDetail({ responsible: ANA });
      return routes[TASK_URL];
    };
    const { fetchImpl, row } = await renderTask(routes);
    fireEvent.click(await within(row).findByRole("button", { name: "Change the responsible person" }));
    const dialog = screen.getByRole("dialog", { name: "Responsible person" });
    const choice = within(dialog).getByLabelText("Responsible person");
    await within(choice).findByRole("option", { name: "Ana Example" });
    expect(within(choice).getAllByRole("option").map((option) => option.textContent)).toEqual([
      "The project's owners",
      "Ada Lovelace",
      "Ana Example",
    ]);
    expect(choice).toHaveValue("");
    fireEvent.change(choice, { target: { value: "person-ana" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    await waitFor(() => expect(row).toHaveTextContent("Ana Example (ana)"));
    expect(puts(fetchImpl)).toEqual([{ responsible: "person-ana" }]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("is set to nobody by an administrator, and a refusal is shown as the API's sentence", async () => {
    const routes = routesAs("administrator", ANA);
    const sentence = "Only an owner of this project or an administrator names a task's responsible person.";
    routes[PUT] = reply(403, { error: sentence, code: "not_permitted" });
    const { fetchImpl, row } = await renderTask(routes);
    fireEvent.click(await within(row).findByRole("button", { name: "Change the responsible person" }));
    const dialog = screen.getByRole("dialog", { name: "Responsible person" });
    const choice = within(dialog).getByLabelText("Responsible person");
    await within(choice).findByRole("option", { name: "Ana Example" });
    expect(choice).toHaveValue("person-ana");
    fireEvent.change(choice, { target: { value: "" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(sentence);
    expect(puts(fetchImpl)).toEqual([{ responsible: null }]);
  });

  it("offers a member only to give up a task that is their own", async () => {
    const routes = routesAs("member", ANA);
    routes[PUT] = () => {
      routes[TASK_URL] = taskDetail({ responsible: null });
      return routes[TASK_URL];
    };
    const { fetchImpl, row } = await renderTask(routes);
    const leave = await within(row).findByRole("button", { name: "Leave it to the owners" });
    expect(within(row).getAllByRole("button")).toEqual([leave]);
    expect(within(row).queryByRole("combobox")).toBeNull();
    fireEvent.click(leave);

    await waitFor(() => expect(row).toHaveTextContent("The project's owners"));
    expect(puts(fetchImpl)).toEqual([{ responsible: null }]);
    expect(within(row).queryByRole("button")).toBeNull();
  });

  it("shows a member why giving up was refused", async () => {
    const routes = routesAs("member", ANA);
    routes[PUT] = reply(403, { error: "You may not change this task.", code: "not_permitted" });
    const { row } = await renderTask(routes);
    fireEvent.click(await within(row).findByRole("button", { name: "Leave it to the owners" }));
    expect(await within(row).findByRole("alert")).toHaveTextContent("You may not change this task.");
  });

  it("offers a member nothing on someone else's task, or on one nobody is named for", async () => {
    const other = await renderTask(routesAs("member", ADA));
    // The session says who is signed in before anything could be offered.
    await waitFor(() => expect(other.fetchImpl.calls.some((call) => call.url === "/api/v1/session")).toBe(true));
    await screen.findAllByText("Ana Example");
    expect(other.row).toHaveTextContent("Ada Lovelace (ada)");
    expect(within(other.row).queryByRole("button")).toBeNull();
    expect(other.fetchImpl.calls.some((call) => call.url === MEMBERS_URL)).toBe(false);
  });

  it("offers a member nothing on a task nobody is named for", async () => {
    const { row } = await renderTask(routesAs("member", null));
    await screen.findAllByText("Ana Example");
    expect(row).toHaveTextContent("The project's owners");
    expect(within(row).queryByRole("button")).toBeNull();
  });
});
