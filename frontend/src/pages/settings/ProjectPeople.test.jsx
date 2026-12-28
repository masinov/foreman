import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { MEMBERS_URL, membersPayload } from "../../testing/accessFixture";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { SAVE_URL, settingsRoutes } from "../../testing/settingsFixture";
import { MEMBER_SESSION, workspacePayloadAs } from "../../testing/workspaceFixture";

const GENERAL = "/dashboard/projects/foreman/settings";
const WORKFLOW = "/dashboard/projects/foreman/settings/workflow";
const ROLES = "/dashboard/projects/foreman/settings/roles";
const PEOPLE = "/dashboard/projects/foreman/settings/people";
const LIST = `GET ${MEMBERS_URL}`;
const OWNERS_ONLY = "Only an owner of this project or an administrator changes its settings.";

function routesAs(role) {
  const routes = settingsRoutes();
  routes[LIST] = membersPayload({ yourRole: role });
  if (role !== "administrator") {
    routes["GET /api/v1/session"] = MEMBER_SESSION;
    routes["GET /api/v1/workspace"] = workspacePayloadAs(role);
  }
  return routes;
}

async function renderPeople(routes = routesAs("owner")) {
  const fetchImpl = createFakeFetch(routes);
  renderApp(PEOPLE, fetchImpl);
  const table = await screen.findByRole("table", { name: "People in this project" });
  await within(table).findByText("Ana Example");
  return { fetchImpl, table };
}

const sent = (fetchImpl, method) => fetchImpl.calls.filter((call) => call.method === method);

describe("People tab of project settings", () => {
  it("is a tab of the same page and lists owners and members", async () => {
    const { table } = await renderPeople();
    const tabs = screen.getByRole("navigation", { name: "Project settings" });
    expect(within(tabs).getByRole("link", { current: "page" })).toHaveTextContent("People");
    expect(document.title).toBe("Foreman settings, People · Foreman");
    const row = (name) => within(table).getByText(name).closest("tr");
    expect(row("Ada Lovelace")).toHaveTextContent("Ada Lovelace ada");
    expect(within(row("Ada Lovelace")).getByLabelText("Role of Ada Lovelace")).toHaveValue("owner");
    expect(within(row("Ana Example")).getByLabelText("Role of Ana Example")).toHaveValue("member");
    expect(row("Ana Example")).toHaveTextContent("3 Nov");
    expect(within(row("Ana Example")).getByRole("button", { name: "Remove Ana Example" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add a person" })).toBeInTheDocument();
    expect(screen.queryByText(/changes who is in it/)).toBeNull();
  });

  it("is read-only for a member, with one sentence saying who changes it", async () => {
    const { table } = await renderPeople(routesAs("member"));
    expect(screen.getByText("Only an owner of this project or an administrator changes who is in it.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add a person" })).toBeNull();
    expect(within(table).queryByRole("button")).toBeNull();
    expect(within(table).queryByRole("combobox")).toBeNull();
    const row = within(table).getByText("Ana Example").closest("tr");
    expect(within(row).getByText("Member")).toBeInTheDocument();
    expect(within(within(table).getByText("Ada Lovelace").closest("tr")).getByText("Owner")).toBeInTheDocument();
  });

  it("adds a person by login with a role and reads the list again", async () => {
    const cy = { person_id: "person-cy", login: "cy", name: "Cy Example", role: "owner", disabled: false, added_at: "2026-11-11T09:00:00Z", added_by: "person:person-ada" };
    let added = false;
    const routes = routesAs("owner");
    const listing = () => membersPayload({ members: added ? [...membersPayload().members, cy] : undefined });
    routes[LIST] = listing;
    routes[`POST ${MEMBERS_URL}`] = () => {
      added = true;
      return listing();
    };
    const { fetchImpl, table } = await renderPeople(routes);

    fireEvent.click(screen.getByRole("button", { name: "Add a person" }));
    const form = screen.getByRole("dialog", { name: "Add a person" });
    fireEvent.click(within(form).getByRole("button", { name: "Add person" }));
    expect(within(form).getByText("Say who, by their login.")).toBeInTheDocument();
    expect(sent(fetchImpl, "POST")).toHaveLength(0);
    expect(within(form).getByLabelText("Role")).toHaveValue("member");
    fireEvent.change(within(form).getByLabelText(/^Login/), { target: { value: " cy " } });
    fireEvent.change(within(form).getByLabelText("Role"), { target: { value: "owner" } });
    fireEvent.click(within(form).getByRole("button", { name: "Add person" }));

    expect(await within(table).findByText("Cy Example")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(sent(fetchImpl, "POST")[0].body).toEqual({ login: "cy", role: "owner" });
  });

  it("shows the API's sentence beside the login when there is no such person", async () => {
    const routes = routesAs("owner");
    routes[`POST ${MEMBERS_URL}`] = reply(400, { error: "There is no person with the login 'zed'.", code: "invalid_request", field: "login" });
    await renderPeople(routes);
    fireEvent.click(screen.getByRole("button", { name: "Add a person" }));
    const form = screen.getByRole("dialog", { name: "Add a person" });
    fireEvent.change(within(form).getByLabelText(/^Login/), { target: { value: "zed" } });
    fireEvent.click(within(form).getByRole("button", { name: "Add person" }));
    expect(await within(form).findByText("There is no person with the login 'zed'.")).toBeInTheDocument();
    expect(within(form).getByLabelText(/^Login/)).toHaveAttribute("aria-invalid", "true");
  });

  it("changes a role through the API", async () => {
    const routes = routesAs("owner");
    routes[`PATCH ${MEMBERS_URL}/person-ana`] = membersPayload();
    const { fetchImpl } = await renderPeople(routes);
    fireEvent.change(screen.getByLabelText("Role of Ana Example"), { target: { value: "owner" } });
    await waitFor(() => expect(sent(fetchImpl, "PATCH")).toHaveLength(1));
    expect(sent(fetchImpl, "PATCH")[0].body).toEqual({ role: "owner" });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows the API's sentence when the only owner would stop being one, and keeps the role", async () => {
    const sentence = "ada is the only owner of Foreman. Make another person an owner first.";
    const routes = routesAs("owner");
    routes[`PATCH ${MEMBERS_URL}/person-ada`] = reply(400, { error: sentence, code: "invalid_request" });
    await renderPeople(routes);
    fireEvent.change(screen.getByLabelText("Role of Ada Lovelace"), { target: { value: "member" } });
    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
    expect(screen.getByLabelText("Role of Ada Lovelace")).toHaveValue("owner");
  });

  it("asks before removing, then removes through the API", async () => {
    let removed = false;
    const routes = routesAs("owner");
    const listing = () => membersPayload({ members: removed ? membersPayload().members.slice(0, 1) : undefined });
    routes[LIST] = listing;
    routes[`DELETE ${MEMBERS_URL}/person-ana`] = () => {
      removed = true;
      return listing();
    };
    const { fetchImpl, table } = await renderPeople(routes);
    fireEvent.click(screen.getByRole("button", { name: "Remove Ana Example" }));
    const confirm = screen.getByRole("dialog", { name: "Remove Ana Example from this project?" });
    expect(sent(fetchImpl, "DELETE")).toHaveLength(0);
    fireEvent.click(within(confirm).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(within(table).queryByText("Ana Example")).toBeNull());
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("keeps the question open with the API's sentence when the removal is refused", async () => {
    const routes = routesAs("owner");
    routes[`DELETE ${MEMBERS_URL}/person-ana`] = reply(403, {
      error: "Only an owner of the project or an administrator can remove a person from the project.",
      code: "not_permitted",
    });
    await renderPeople(routes);
    fireEvent.click(screen.getByRole("button", { name: "Remove Ana Example" }));
    const confirm = screen.getByRole("dialog", { name: "Remove Ana Example from this project?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Remove" }));
    expect(await within(confirm).findByRole("alert")).toHaveTextContent(
      "Only an owner of the project or an administrator can remove a person from the project.",
    );
  });
});

describe("project settings for a member", () => {
  it("shows General read-only: every control off, no Save, and one sentence", async () => {
    const fetchImpl = createFakeFetch(routesAs("member"));
    renderApp(GENERAL, fetchImpl);
    const spend = await screen.findByLabelText("Spend per sprint");
    expect(await screen.findByText(OWNERS_ONLY)).toBeInTheDocument();
    expect(spend).toBeDisabled();
    expect(screen.getByLabelText("Approve merges")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Discard" })).toBeNull();
    expect(fetchImpl.calls.some((call) => `${call.method} ${call.url}` === SAVE_URL)).toBe(false);
  });

  it("leaves General as it is for an owner", async () => {
    renderApp(GENERAL, createFakeFetch(routesAs("owner")));
    const spend = await screen.findByLabelText("Spend per sprint");
    await screen.findByRole("button", { name: "Project: Foreman. Change project" });
    expect(spend).toBeEnabled();
    expect(screen.getByRole("button", { name: "Save changes" })).toBeInTheDocument();
    expect(screen.queryByText(OWNERS_ONLY)).toBeNull();
  });

  it("does not offer to remove working copies", async () => {
    renderApp(GENERAL, createFakeFetch(routesAs("member")));
    await screen.findByRole("table", { name: "Working copies" });
    await screen.findByText(OWNERS_ONLY);
    expect(screen.queryByRole("button", { name: "Remove unused" })).toBeNull();
  });

  it("shows the workflow without the ways to change it, and one sentence", async () => {
    renderApp(WORKFLOW, createFakeFetch(routesAs("member")));
    await screen.findByRole("table", { name: "Steps of the workflow" });
    expect(await screen.findByText(OWNERS_ONLY)).toBeInTheDocument();
    for (const name of ["More", "Edit steps", "New workflow", /^Edit workflow/]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it("keeps the ways to change the workflow for an owner", async () => {
    renderApp(WORKFLOW, createFakeFetch(routesAs("owner")));
    await screen.findByRole("table", { name: "Steps of the workflow" });
    await screen.findByRole("button", { name: "Project: Foreman. Change project" });
    for (const name of ["Edit steps", "New workflow"]) {
      expect(screen.getByRole("button", { name })).toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole("button", { name: "More" }));
    expect(screen.getByRole("menuitem", { name: "Use another workflow" })).toBeInTheDocument();
    expect(screen.queryByText(OWNERS_ONLY)).toBeNull();
  });

  it("shows the roles without New role or Edit, and one sentence", async () => {
    renderApp(ROLES, createFakeFetch(routesAs("member")));
    await screen.findByRole("table", { name: "Roles" });
    expect(await screen.findByText(OWNERS_ONLY)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New role" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Edit role/ })).toBeNull();
  });

  it("keeps New role and Edit for an owner", async () => {
    renderApp(ROLES, createFakeFetch(routesAs("owner")));
    await screen.findByRole("table", { name: "Roles" });
    await screen.findByRole("button", { name: "Project: Foreman. Change project" });
    expect(screen.getByRole("button", { name: "New role" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^Edit role/ }).length).toBeGreaterThan(0);
    expect(screen.queryByText(OWNERS_ONLY)).toBeNull();
  });
});
