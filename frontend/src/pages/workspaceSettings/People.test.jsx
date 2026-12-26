import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";

import { accessRoutes, CHANNEL, issuedLink, PEOPLE, TOKEN } from "../../testing/accessFixture";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { MEMBER_SESSION, workspacePayloadAs } from "../../testing/workspaceFixture";

const [ADA, ANA, BEN] = PEOPLE;

function section(name) {
  return screen.getByRole("region", { name });
}

async function openPage(routes = accessRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  renderApp("/dashboard/settings", fetchImpl);
  await screen.findByRole("table", { name: "API tokens" });
  return fetchImpl;
}

async function openPeople(routes = accessRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  renderApp("/dashboard/people", fetchImpl);
  const table = await screen.findByRole("table", { name: "People" });
  await within(table).findByText("Ana Example");
  return { fetchImpl, table };
}

const posts = (fetchImpl) => fetchImpl.calls.filter((call) => call.method === "POST");

/** The menu of what is done to an account less often. */
const more = (name) => fireEvent.click(screen.getByRole("button", { name: `More for ${name}` }));

function choose(name, item) {
  more(name);
  fireEvent.click(screen.getByRole("menuitem", { name: item }));
}

describe("The people page", () => {
  it("lists every account with its login and its state", async () => {
    const { table } = await openPeople();
    const row = (name) => within(table).getByText(name).closest("tr");
    expect(row("Ada Lovelace")).toHaveTextContent("Ada Lovelace ada");
    expect(row("Ada Lovelace")).toHaveTextContent("Administrator");
    expect(row("Ana Example")).toHaveTextContent("Active, no password yet");
    expect(row("Ben Example")).toHaveTextContent("Disabled 8 Nov");
    // A disabled person is offered Enable and nothing else.
    expect(within(row("Ben Example")).getAllByRole("button").map((button) => button.textContent)).toEqual(["Enable"]);
    expect(within(row("Ana Example")).getByRole("button", { name: "New password link for Ana Example" })).toBeInTheDocument();
    more("Ana Example");
    expect(screen.getAllByRole("menuitem").map((item) => item.textContent)).toEqual(["Make administrator", "Disable"]);
    more("Ana Example");
    more("Ada Lovelace");
    expect(screen.getByRole("menuitem", { name: "Stop being administrator" })).toBeInTheDocument();
  });

  it("says whose it is to someone who is not an administrator, and does not ask for the accounts", async () => {
    const fetchImpl = createFakeFetch(accessRoutes({ session: MEMBER_SESSION }));
    renderApp("/dashboard/people", fetchImpl);
    expect(await screen.findByText(/^Only an administrator sees and manages the accounts\./)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "People" })).toBeNull();
    expect(fetchImpl.calls.some((call) => call.url === "/api/v1/people")).toBe(false);
  });

  it("adds a person and shows the link to set a password once, with a copy button", async () => {
    const writeText = vi.fn().mockResolvedValue();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const cy = { ...ANA, id: "person-cy", login: "cy", name: "Cy Example" };
    let added = false;
    const routes = accessRoutes();
    routes["GET /api/v1/people"] = () => ({ people: added ? [...PEOPLE, cy] : PEOPLE });
    routes["POST /api/v1/people"] = () => {
      added = true;
      return issuedLink(cy, "s3cret-once");
    };
    const { fetchImpl, table } = await openPeople(routes);

    fireEvent.click(within(section("Accounts")).getByRole("button", { name: "Add a person" }));
    const form = screen.getByRole("dialog", { name: "Add a person" });
    fireEvent.click(within(form).getByRole("button", { name: "Add person" }));
    expect(within(form).getByText("A person needs a login.")).toBeInTheDocument();
    expect(within(form).getByText("A person needs a name.")).toBeInTheDocument();
    expect(posts(fetchImpl)).toHaveLength(0);
    fireEvent.change(within(form).getByLabelText(/^Login/), { target: { value: " cy " } });
    fireEvent.change(within(form).getByLabelText(/^Name/), { target: { value: "Cy Example" } });
    fireEvent.click(within(form).getByRole("button", { name: "Add person" }));

    const shown = await screen.findByRole("dialog", { name: "Copy the link now" });
    const link = `${window.location.origin}/dashboard/set-password/s3cret-once`;
    expect(within(shown).getByText(link)).toBeInTheDocument();
    expect(shown).toHaveTextContent("Give this link to Cy Example");
    expect(shown).toHaveTextContent("This is the only time it is shown. Foreman does not store it.");
    expect(shown).toHaveTextContent(/It works once, until 12 Nov( \d{4})?, \d\d:\d\d\./);
    expect(posts(fetchImpl)[0].body).toEqual({ login: "cy", name: "Cy Example", is_administrator: false });
    fireEvent.click(within(shown).getByRole("button", { name: "Copy link" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(link));

    // The list reloaded with the new person; closing drops the link for good.
    expect(await within(table).findByText("Cy Example")).toBeInTheDocument();
    fireEvent.click(within(shown).getByRole("button", { name: "Done" }));
    expect(document.body.textContent).not.toContain("s3cret-once");
  });

  it("can make the new person an administrator", async () => {
    const routes = accessRoutes();
    routes["POST /api/v1/people"] = issuedLink({ ...ANA, is_administrator: true });
    const { fetchImpl } = await openPeople(routes);
    fireEvent.click(within(section("Accounts")).getByRole("button", { name: "Add a person" }));
    const form = screen.getByRole("dialog", { name: "Add a person" });
    fireEvent.change(within(form).getByLabelText(/^Login/), { target: { value: "cy" } });
    fireEvent.change(within(form).getByLabelText(/^Name/), { target: { value: "Cy Example" } });
    fireEvent.click(within(form).getByRole("checkbox", { name: /^Administrator/ }));
    fireEvent.click(within(form).getByRole("button", { name: "Add person" }));
    await screen.findByRole("dialog", { name: "Copy the link now" });
    expect(posts(fetchImpl)[0].body.is_administrator).toBe(true);
  });

  it("keeps the form open with the API's sentence when the login is taken", async () => {
    const routes = accessRoutes();
    routes["POST /api/v1/people"] = reply(400, { error: "There is already a person with the login ana", code: "invalid_request" });
    await openPeople(routes);
    fireEvent.click(within(section("Accounts")).getByRole("button", { name: "Add a person" }));
    const form = screen.getByRole("dialog", { name: "Add a person" });
    fireEvent.change(within(form).getByLabelText(/^Login/), { target: { value: "ana" } });
    fireEvent.change(within(form).getByLabelText(/^Name/), { target: { value: "Ana Again" } });
    fireEvent.click(within(form).getByRole("button", { name: "Add person" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("There is already a person with the login ana.");
    expect(screen.queryByRole("dialog", { name: "Copy the link now" })).toBeNull();
  });

  it("asks before making a new password link, then shows it once", async () => {
    const routes = accessRoutes();
    routes[`POST /api/v1/people/${ANA.id}/reset-password`] = issuedLink(ANA, "fresh-link");
    const { fetchImpl } = await openPeople(routes);
    fireEvent.click(screen.getByRole("button", { name: "New password link for Ana Example" }));
    const confirm = screen.getByRole("dialog", { name: "Make a new password link for Ana Example?" });
    expect(confirm).toHaveTextContent("They are signed out everywhere.");
    expect(posts(fetchImpl)).toHaveLength(0);
    fireEvent.click(within(confirm).getByRole("button", { name: "Make the link" }));
    const shown = await screen.findByRole("dialog", { name: "Copy the link now" });
    expect(within(shown).getByText(`${window.location.origin}/dashboard/set-password/fresh-link`)).toBeInTheDocument();
    expect(posts(fetchImpl).map((call) => call.url)).toEqual([`/api/v1/people/${ANA.id}/reset-password`]);
  });

  it("asks before disabling, and disables through the API", async () => {
    let disabled = false;
    const routes = accessRoutes();
    routes["GET /api/v1/people"] = () => ({
      people: [ADA, disabled ? { ...ANA, disabled: true, disabled_at: "2026-11-11T09:00:00Z" } : ANA],
    });
    routes[`POST /api/v1/people/${ANA.id}/disable`] = () => {
      disabled = true;
      return { person: { ...ANA, disabled: true } };
    };
    const { fetchImpl, table } = await openPeople(routes);
    choose("Ana Example", "Disable");
    const confirm = screen.getByRole("dialog", { name: "Disable Ana Example?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
    expect(posts(fetchImpl)).toHaveLength(0);

    choose("Ana Example", "Disable");
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Disable" }));
    expect(await within(table).findByText("Disabled 11 Nov")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(within(table).getByRole("button", { name: "Enable Ana Example" })).toBeInTheDocument();
  });

  it("keeps the question open with the API's sentence when the only administrator cannot be disabled", async () => {
    const sentence = "ada is the only administrator who can sign in. Make another person an administrator first.";
    const routes = accessRoutes();
    routes[`POST /api/v1/people/${ADA.id}/disable`] = reply(400, { error: sentence, code: "invalid_request" });
    await openPeople(routes);
    choose("Ada Lovelace", "Disable");
    const confirm = screen.getByRole("dialog", { name: "Disable Ada Lovelace?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Disable" }));
    expect(await within(confirm).findByRole("alert")).toHaveTextContent(sentence);
  });

  it("enables a person, and makes and unmakes an administrator, without asking", async () => {
    const routes = accessRoutes();
    routes[`POST /api/v1/people/${BEN.id}/enable`] = { person: { ...BEN, disabled: false } };
    routes[`POST /api/v1/people/${ANA.id}/administrator`] = { person: { ...ANA, is_administrator: true } };
    const { fetchImpl } = await openPeople(routes);
    fireEvent.click(screen.getByRole("button", { name: "Enable Ben Example" }));
    await waitFor(() => expect(posts(fetchImpl)).toHaveLength(1));
    await waitFor(() => expect(screen.getByRole("button", { name: "More for Ana Example" })).toBeEnabled());
    choose("Ana Example", "Make administrator");
    await waitFor(() => expect(posts(fetchImpl)).toHaveLength(2));
    expect(posts(fetchImpl)[1].url).toBe(`/api/v1/people/${ANA.id}/administrator`);
    expect(posts(fetchImpl)[1].body).toEqual({ is_administrator: true });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("shows the API's sentence when the last administrator cannot stop being one", async () => {
    const sentence = "ada is the only administrator who can sign in.";
    const routes = accessRoutes();
    routes[`POST /api/v1/people/${ADA.id}/administrator`] = reply(400, { error: sentence, code: "invalid_request" });
    await openPeople(routes);
    choose("Ada Lovelace", "Stop being administrator");
    expect(await within(section("Accounts")).findByRole("alert")).toHaveTextContent(sentence);
  });
});

describe("the workspace's workflows and roles for someone who is not an administrator", () => {
  it("are listed without the ways to change them, with one sentence", async () => {
    const routes = accessRoutes({ session: MEMBER_SESSION });
    routes["GET /api/v1/workspace"] = workspacePayloadAs("owner");
    renderApp("/dashboard/roles-and-workflows", createFakeFetch(routes));
    await screen.findByRole("table", { name: "Workflows" });
    await screen.findByRole("table", { name: "Roles" });
    expect(await screen.findByText("Only an administrator changes the workspace's workflows and roles.")).toBeInTheDocument();
    for (const name of ["New workflow", "New role", /^Edit workflow/, /^Edit role/]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
  });

  it("are an administrator's to change", async () => {
    renderApp("/dashboard/roles-and-workflows", createFakeFetch(accessRoutes()));
    expect(await screen.findByRole("button", { name: "New workflow" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "New role" })).toBeInTheDocument();
    expect(screen.queryByText(/Only an administrator changes/)).toBeNull();
  });
});

describe("tokens and channels for a member of a project", () => {
  function memberRoutes(role = "member") {
    const routes = accessRoutes({ session: MEMBER_SESSION });
    routes["GET /api/v1/workspace"] = workspacePayloadAs(role);
    return routes;
  }

  it("lists them without the controls only an owner has, and says who has them", async () => {
    await openPage(memberRoutes());
    const access = section("Access");
    expect(await within(access).findByText(/Only an owner of a project or an administrator makes or revokes its tokens/)).toHaveTextContent(
      "You are a member of Foreman, Other project.",
    );
    expect(within(access).getByText(TOKEN.name)).toBeInTheDocument();
    expect(within(access).queryByRole("button", { name: "New token" })).toBeNull();
    expect(within(access).queryByRole("button", { name: /^Revoke/ })).toBeNull();
    const channels = section("Notification channels");
    expect(await within(channels).findByText(CHANNEL.name)).toBeInTheDocument();
    expect(within(channels).getByText(/Only an owner of a project or an administrator adds or removes its channels/)).toBeInTheDocument();
    expect(within(channels).queryByRole("button")).toBeNull();
  });

  it("keeps them for an owner", async () => {
    await openPage(memberRoutes("owner"));
    const access = section("Access");
    expect(await within(access).findByRole("button", { name: `Revoke ${TOKEN.name}` })).toBeInTheDocument();
    expect(within(access).getByRole("button", { name: "New token" })).toBeInTheDocument();
    expect(within(access).queryByText(/Only an owner/)).toBeNull();
    expect(await within(section("Notification channels")).findByRole("button", { name: `Remove ${CHANNEL.name}` })).toBeInTheDocument();
  });
});
