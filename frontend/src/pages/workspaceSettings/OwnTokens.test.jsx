import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { vi } from "vitest";

import { accessRoutes, OWN_CLI_TOKEN, OWN_TOKEN, OWN_TOKENS } from "../../testing/accessFixture";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { MEMBER_SESSION, workspacePayloadAs } from "../../testing/workspaceFixture";
import { tokenState } from "./OwnTokensSection";

const URL = "/api/v1/session/tokens";

function section() {
  return screen.getByRole("region", { name: "Your tokens" });
}

async function openTokens(routes = accessRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  renderApp("/dashboard/settings", fetchImpl);
  const table = await screen.findByRole("table", { name: "Your tokens" });
  await within(table).findByText(OWN_TOKEN.name);
  return { fetchImpl, table };
}

const posts = (fetchImpl) => fetchImpl.calls.filter((call) => call.method === "POST");

function fillNew(name, days) {
  const form = screen.getByRole("dialog", { name: "New token" });
  fireEvent.change(within(form).getByLabelText(/^Name/), { target: { value: name } });
  if (days !== undefined) fireEvent.change(within(form).getByLabelText(/^Days until it expires/), { target: { value: days } });
  fireEvent.click(within(form).getByRole("button", { name: "Create token" }));
  return form;
}

describe("Your tokens in workspace settings", () => {
  it("lists the person's tokens with their kind, dates and state", async () => {
    const { table } = await openTokens();
    expect(
      within(section()).getByText("A token acts as you in every project you are in. A script's token cannot decide a gate."),
    ).toBeInTheDocument();
    expect(within(table).getAllByRole("columnheader").map((header) => header.textContent)).toEqual([
      "Token",
      "Kind",
      "Created",
      "Last used",
      "Expires",
      "Actions",
    ]);
    const row = (name) => within(table).getByText(name).closest("tr");
    const cells = (name) => within(row(name)).getAllByRole("cell").map((cell) => cell.textContent);
    expect(cells("nightly-report").slice(0, 4)).toEqual(["nightly-report", "Script", "6 Nov", "9 Nov"]);
    expect(cells("nightly-report")[4]).toMatch(/^\d{1,2} [A-Z][a-z]{2}( \d{4})?$/);
    expect(within(row("nightly-report")).getByRole("button", { name: "Revoke nightly-report" })).toBeInTheDocument();
    expect(cells("foreman on laptop").slice(1, 4)).toEqual(["Command line", "4 Nov", "Never"]);
    expect(within(row("foreman on laptop")).getByRole("button", { name: "Revoke foreman on laptop" })).toBeInTheDocument();
    expect(cells("old-script")[0]).toBe("old-script Revoked 7 Nov");
    expect(cells("last-year")[0]).toBe("last-year Expired");
    for (const name of ["old-script", "last-year"]) expect(within(row(name)).queryByRole("button")).toBeNull();
  });

  it("is there for someone who is not an administrator", async () => {
    const routes = accessRoutes({ session: MEMBER_SESSION });
    routes["GET /api/v1/workspace"] = workspacePayloadAs("member");
    await openTokens(routes);
    expect(screen.queryByRole("region", { name: "People" })).toBeNull();
    expect(within(section()).getByRole("button", { name: "New token" })).toBeInTheDocument();
  });

  it("says so when there are none", async () => {
    renderApp("/dashboard/settings", createFakeFetch(accessRoutes({ ownTokens: [] })));
    expect(await screen.findByText(/No tokens yet\. Create one for a script/)).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Your tokens" })).toBeNull();
  });

  it("creates a token, shows it once with a copy button and how to use it, and reloads the list", async () => {
    const writeText = vi.fn().mockResolvedValue();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const made = { ...OWN_TOKEN, id: "pat-3", name: "weekly-export", last_used_at: null };
    let created = false;
    const routes = accessRoutes();
    routes[`GET ${URL}`] = () => ({ tokens: created ? [made, ...OWN_TOKENS] : OWN_TOKENS });
    routes[`POST ${URL}`] = () => {
      created = true;
      return { ...made, secret: "fmp_shown-once" };
    };
    const { fetchImpl, table } = await openTokens(routes);

    fireEvent.click(within(section()).getByRole("button", { name: "New token" }));
    const form = screen.getByRole("dialog", { name: "New token" });
    expect(within(form).getByLabelText(/^Days until it expires/)).toHaveValue("90");
    fireEvent.click(within(form).getByRole("button", { name: "Create token" }));
    expect(within(form).getByText("A token needs a name.")).toBeInTheDocument();
    fillNew("weekly-export", "400");
    expect(within(form).getByText("A token lasts from 1 to 365 days.")).toBeInTheDocument();
    expect(posts(fetchImpl)).toHaveLength(0);
    fillNew(" weekly-export ", "30");

    const shown = await screen.findByRole("dialog", { name: "Copy the token now" });
    expect(posts(fetchImpl)).toEqual([{ method: "POST", url: URL, body: { name: "weekly-export", expires_in_days: 30 } }]);
    expect(within(shown).getByText("fmp_shown-once")).toBeInTheDocument();
    expect(shown).toHaveTextContent("This is the only time the token weekly-export is shown.");
    expect(shown).toHaveTextContent("Authorization: Bearer <token>");
    fireEvent.click(within(shown).getByRole("button", { name: "Copy token" }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("fmp_shown-once"));

    // The list reloaded with the new token; closing drops the secret for good.
    expect(await within(table).findByText("weekly-export")).toBeInTheDocument();
    fireEvent.click(within(shown).getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.body.textContent).not.toContain("fmp_shown-once");
  });

  it("shows the server's sentence under the field it is about", async () => {
    const routes = accessRoutes();
    routes[`POST ${URL}`] = reply(400, { error: "You already have a token with this name", code: "invalid_request", field: "name" });
    await openTokens(routes);
    fireEvent.click(within(section()).getByRole("button", { name: "New token" }));
    const form = fillNew("nightly-report");
    expect(await within(form).findByText("You already have a token with this name.")).toBeInTheDocument();
    expect(within(form).getByLabelText(/^Name/)).toHaveAttribute("aria-invalid", "true");

    routes[`POST ${URL}`] = reply(400, { error: "A token lasts at most 180 days", code: "invalid_request", field: "expires_in_days" });
    fillNew("another", "200");
    expect(await within(form).findByText("A token lasts at most 180 days.")).toBeInTheDocument();
    expect(within(form).getByLabelText(/^Days until it expires/)).toHaveAttribute("aria-invalid", "true");
    expect(screen.queryByRole("dialog", { name: "Copy the token now" })).toBeNull();
  });

  it("asks before revoking, and revokes through the API", async () => {
    let revoked = false;
    const routes = accessRoutes();
    routes[`GET ${URL}`] = () => ({
      tokens: [revoked ? { ...OWN_TOKEN, revoked_at: "2026-11-11T09:00:00Z" } : OWN_TOKEN, OWN_CLI_TOKEN],
    });
    routes[`POST ${URL}/pat-2/revoke`] = () => {
      revoked = true;
      return { ...OWN_TOKEN, revoked_at: "2026-11-11T09:00:00Z" };
    };
    const { fetchImpl, table } = await openTokens(routes);

    fireEvent.click(screen.getByRole("button", { name: "Revoke nightly-report" }));
    const confirm = screen.getByRole("dialog", { name: "Revoke nightly-report?" });
    expect(confirm).toHaveTextContent("Whatever uses this token stops being able to act as you.");
    fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
    expect(posts(fetchImpl)).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "Revoke nightly-report" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Revoke token" }));
    expect(await within(table).findByText("Revoked 11 Nov")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(posts(fetchImpl).map((call) => call.url)).toEqual([`${URL}/pat-2/revoke`]);
    expect(screen.queryByRole("button", { name: "Revoke nightly-report" })).toBeNull();

    // The command line's sign-in is revoked the same way, and says what follows.
    fireEvent.click(screen.getByRole("button", { name: "Revoke foreman on laptop" }));
    expect(screen.getByRole("dialog", { name: "Revoke foreman on laptop?" })).toHaveTextContent(
      "The command line that signed in with it is signed out.",
    );
  });

  it("keeps the question open with the API's sentence when revoking is refused", async () => {
    const routes = accessRoutes();
    routes[`POST ${URL}/pat-2/revoke`] = reply(404, { error: "You have no token pat-2", code: "not_found" });
    await openTokens(routes);
    fireEvent.click(screen.getByRole("button", { name: "Revoke nightly-report" }));
    const confirm = screen.getByRole("dialog", { name: "Revoke nightly-report?" });
    fireEvent.click(within(confirm).getByRole("button", { name: "Revoke token" }));
    expect(await within(confirm).findByRole("alert")).toHaveTextContent("You have no token pat-2.");
  });
});

describe("tokenState", () => {
  const now = Date.parse("2026-11-11T12:00:00Z");
  it("reads the state from the dates the server sends", () => {
    expect(tokenState({ revoked_at: null, expires_at: "2026-11-12T00:00:00Z" }, now)).toBe("active");
    expect(tokenState({ revoked_at: null, expires_at: "2026-11-11T12:00:00Z" }, now)).toBe("expired");
    expect(tokenState({ revoked_at: "2026-11-01T00:00:00Z", expires_at: "2026-11-10T00:00:00Z" }, now)).toBe("revoked");
    expect(tokenState({ revoked_at: null, expires_at: null }, now)).toBe("active");
  });
});
