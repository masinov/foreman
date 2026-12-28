import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { accessRoutes, CHANNEL, MACHINE, MEMBERS_URL, membersPayload, RUNNERS, TOKEN } from "../../testing/accessFixture";
import { SESSION } from "../../testing/workspaceFixture";
import { definitionsPayload, DEVELOPMENT, editableRole, LIGHT } from "../../testing/settingsFixture";

function section(name) {
  return screen.getByRole("region", { name });
}

async function openPage(routes = accessRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  renderApp("/dashboard/settings", fetchImpl);
  await screen.findByRole("table", { name: "API tokens" });
  return fetchImpl;
}

async function openDefinitions(routes = accessRoutes()) {
  const fetchImpl = createFakeFetch(routes);
  renderApp("/dashboard/roles-and-workflows", fetchImpl);
  await screen.findByRole("table", { name: "Workflows" });
  return fetchImpl;
}

describe("Workspace settings", () => {
  it("renders its sections from the server and is the bar's Settings", async () => {
    await openPage();
    expect(screen.getByRole("heading", { name: "Settings", level: 1 })).toBeInTheDocument();
    expect(
      screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent),
    ).toEqual(["Project tokens", "Your tokens", "Notification channels", "Runners", "Your account", "This machine"]);
    const bar = screen.getByRole("navigation", { name: "Workspace" });
    expect(within(bar).getByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
    expect(document.title).toBe("Workspace settings · Foreman");
  });

  describe("workflows and roles", () => {
    const sent = (fetchImpl, method) => fetchImpl.calls.filter((call) => call.method === method);

    it("are a page of their own", async () => {
      await openDefinitions();
      expect(screen.getByRole("heading", { name: "Roles and workflows", level: 1 })).toBeInTheDocument();
      expect(screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent)).toEqual(["Workflows 2", "Roles 2"]);
      expect(document.title).toBe("Roles and workflows · Foreman");
    });

    it("says what a shared workflow is warned about, on the page and in its editor", async () => {
      const routes = accessRoutes();
      const payload = definitionsPayload();
      payload.workflows[1].warnings = ["Step 'test' has no route for a conflict."];
      routes["GET /api/v1/definitions"] = payload;
      await openDefinitions(routes);
      expect(within(section(/^Workflows/)).getByText(/has no route for a conflict/)).toHaveTextContent(
        "Warning for Light Review light: Step 'test' has no route for a conflict.",
      );
      fireEvent.click(await screen.findByRole("button", { name: "Edit workflow Light Review" }));
      const dialog = await screen.findByRole("dialog", { name: "Light Review" });
      expect(within(dialog).getByText(/has no route for a conflict/)).toBeInTheDocument();
    });

    it("lists the workflows with the projects that use each, and the roles", async () => {
      await openDefinitions();
      const workflows = within(within(section(/^Workflows/)).getByRole("table", { name: "Workflows" }));
      const development = workflows.getByText("Standard Development").closest("tr");
      expect(within(development).getByText("Foreman, Other project")).toBeInTheDocument();
      const light = workflows.getByText("Light Review").closest("tr");
      expect(within(light).getByText("No project")).toBeInTheDocument();
      const roles = within(within(section(/^Roles/)).getByRole("table", { name: "Roles" }));
      expect(roles.getByText("Developer")).toBeInTheDocument();
      expect(roles.getByText("Each project's default")).toBeInTheDocument();
      expect(within(section(/^Workflows/)).getByRole("button", { name: "New workflow" })).toBeInTheDocument();
      expect(within(section(/^Roles/)).getByRole("button", { name: "New role" })).toBeInTheDocument();
    });

    it("draws a workflow in its row, with its steps in words", async () => {
      const fetchImpl = await openDefinitions();
      fetchImpl.routes["GET /api/v1/workflows"] = { workflows: [DEVELOPMENT, LIGHT] };
      const button = screen.getByRole("button", { name: "3 steps of Light Review" });
      expect(button).toHaveAttribute("aria-expanded", "false");
      fireEvent.click(button);
      expect(button).toHaveAttribute("aria-expanded", "true");
      expect(await screen.findByRole("img", { name: "The workflow light" })).toBeInTheDocument();
      expect(screen.getByRole("table", { name: "Steps of the workflow" })).toHaveTextContent("Plan approval");
      fireEvent.click(button);
      expect(screen.queryByRole("img", { name: "The workflow light" })).toBeNull();
    });

    it("edits a role and saves it as the workspace's", async () => {
      const fetchImpl = await openDefinitions();
      fetchImpl.routes["PUT /api/v1/roles/code_reviewer"] = definitionsPayload();
      fireEvent.click(screen.getByRole("button", { name: "Edit role Code Reviewer" }));
      const dialog = await screen.findByRole("dialog", { name: "Code Reviewer" });
      fireEvent.change(within(dialog).getByLabelText("Model"), { target: { value: "claude-opus-5-5" } });
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
      expect(sent(fetchImpl, "PUT")[0].url).toMatch(/\/api\/v1\/roles\/code_reviewer$/);
      expect(sent(fetchImpl, "PUT")[0].body.fields.models).toEqual(["claude-opus-5-5"]);
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    });

    it("saves what an approval needs as the workspace's, every project's default", async () => {
      const routes = accessRoutes();
      routes["GET /api/v1/definitions"] = definitionsPayload({ roles: [editableRole({ approve_needs: "checked" })] });
      const fetchImpl = await openDefinitions(routes);
      fetchImpl.routes["PUT /api/v1/roles/code_reviewer"] = definitionsPayload();
      fireEvent.click(screen.getByRole("button", { name: "Edit role Code Reviewer" }));
      const dialog = await screen.findByRole("dialog", { name: "Code Reviewer" });
      expect(within(dialog).getByLabelText("An approval needs")).toHaveValue("checked");
      fireEvent.change(within(dialog).getByLabelText("An approval needs"), { target: { value: "ran" } });
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
      expect(sent(fetchImpl, "PUT")[0].url).toMatch(/\/api\/v1\/roles\/code_reviewer$/);
      expect(sent(fetchImpl, "PUT")[0].body.fields.approve_needs).toBe("ran");
    });

    it("edits a workflow's steps and saves them as the workspace's", async () => {
      const fetchImpl = await openDefinitions();
      fetchImpl.routes["PUT /api/v1/workflows/development"] = definitionsPayload();
      fireEvent.click(screen.getByRole("button", { name: "Edit workflow Standard Development" }));
      const dialog = await screen.findByRole("dialog", { name: "Standard Development" });
      fireEvent.click(within(dialog).getByRole("button", { name: "Save" }));

      await waitFor(() => expect(sent(fetchImpl, "PUT")).toHaveLength(1));
      expect(sent(fetchImpl, "PUT")[0].url).toMatch(/\/api\/v1\/workflows\/development$/);
    });

    it("offers the way back to the shipped role for one the workspace changed", async () => {
      const routes = accessRoutes();
      routes["GET /api/v1/definitions"] = definitionsPayload({ roles: [editableRole({ origin: "changed" })] });
      await openDefinitions(routes);
      expect(screen.getByText("changed")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Edit role Code Reviewer" }));
      const dialog = await screen.findByRole("dialog", { name: "Code Reviewer" });
      expect(within(dialog).getByRole("button", { name: "Back to the shipped role" })).toBeInTheDocument();
    });
  });

  describe("access", () => {
    it("lists tokens with scopes, dates and last use", async () => {
      await openPage();
      const access = section("Project tokens");
      const tokens = within(within(access).getByRole("table", { name: "API tokens" }));
      const row = tokens.getByText("pagerduty").closest("tr");
      expect(within(row).getByText("intake")).toBeInTheDocument();
      expect(within(row).getByText("1 Nov")).toBeInTheDocument();
      expect(within(row).getByText("10 Nov")).toBeInTheDocument();
      expect(within(row).getByRole("button", { name: "Revoke pagerduty" })).toBeInTheDocument();
      const revoked = tokens.getByText("old-ci").closest("tr");
      expect(within(revoked).getByText("Never")).toBeInTheDocument();
      expect(within(revoked).getByText("Revoked 5 Nov")).toBeInTheDocument();
      expect(within(revoked).queryByRole("button", { name: /Revoke/ })).toBeNull();
    });

    it("says who is signed in, whether they administer, and no identity provider when there is none", async () => {
      await openPage();
      const account = section("Your account");
      expect(await within(account).findByText("Ada Lovelace")).toHaveTextContent("Ada Lovelace ada");
      expect(within(account).getByText("Administrator").closest(".setting-row")).toHaveTextContent("Yes");
      expect(within(account).queryByText("Identity provider")).toBeNull();
    });

    it("names the identity provider, and does not call a member an administrator", async () => {
      const session = {
        ...SESSION, person_id: "person-grace", login: "grace", name: "Grace Hopper", is_administrator: false,
        identity_provider: { name: "Example SSO" },
      }; // prettier-ignore
      renderApp("/dashboard/settings", createFakeFetch(accessRoutes({ session })));
      const account = await screen.findByRole("region", { name: "Your account" });
      expect(await within(account).findByText("Grace Hopper")).toHaveTextContent("Grace Hopper grace");
      expect(within(account).getByText("Administrator").closest(".setting-row")).toHaveTextContent("No");
      expect(within(account).getByText("Identity provider").closest(".setting-row")).toHaveTextContent("Example SSO");
    });

    it("says so when there are no tokens", async () => {
      renderApp("/dashboard/settings", createFakeFetch(accessRoutes({ tokens: [] })));
      expect(await screen.findByText(/No tokens yet/)).toBeInTheDocument();
    });

    it("creates a token, shows the secret once with a copy button, and reloads the list", async () => {
      const writeText = vi.fn().mockResolvedValue();
      Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
      const secret = "fmn_the-only-time-you-see-this";
      let created = false;
      const routes = accessRoutes();
      routes["GET /api/v1/tokens"] = () => ({
        tokens: created ? [{ ...TOKEN, id: "tok-2", name: "ci" }, TOKEN] : [TOKEN],
        scopes: ["intake"],
      });
      routes["POST /api/v1/projects/foreman/tokens"] = () => {
        created = true;
        return { ...TOKEN, id: "tok-2", name: "ci", secret };
      };
      const fetchImpl = await openPage(routes);

      fireEvent.click(within(section("Project tokens")).getByRole("button", { name: "New token" }));
      const form = screen.getByRole("dialog", { name: "New token" });
      fireEvent.click(within(form).getByRole("button", { name: "Create token" }));
      expect(within(form).getByText("A token needs a name.")).toBeInTheDocument();
      fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "ci" } });
      fireEvent.click(within(form).getByRole("button", { name: "Create token" }));

      const shown = await screen.findByRole("dialog", { name: "Copy the secret now" });
      expect(within(shown).getByText(secret)).toBeInTheDocument();
      expect(fetchImpl.calls.find((call) => call.method === "POST").body).toEqual({ name: "ci", scopes: ["intake"] });
      fireEvent.click(within(shown).getByRole("button", { name: "Copy secret" }));
      await waitFor(() => expect(writeText).toHaveBeenCalledWith(secret));
      expect(await within(shown).findByRole("button", { name: "Copied" })).toBeInTheDocument();

      // The list reloaded and shows the new token; closing drops the secret for good.
      expect(await screen.findByText("ci")).toBeInTheDocument();
      fireEvent.click(within(shown).getByRole("button", { name: "Done" }));
      expect(screen.queryByText(secret)).toBeNull();
      expect(document.body.textContent).not.toContain(secret);
      expect(fetchImpl.calls.filter((call) => call.url === "/api/v1/tokens")).toHaveLength(2);
    });

    it("names a responsible person for a token only when one is chosen, and shows it in the list", async () => {
      const ana = { id: "person-ana", login: "ana", name: "Ana Example" };
      const routes = accessRoutes({ tokens: [{ ...TOKEN, responsible: ana }, { ...TOKEN, id: "tok-3", name: "ci" }] });
      routes[`GET ${MEMBERS_URL}`] = membersPayload();
      routes["POST /api/v1/projects/foreman/tokens"] = { ...TOKEN, id: "tok-2", name: "bot", secret: "fmn_x" };
      const fetchImpl = await openPage(routes);
      const posted = () => fetchImpl.calls.filter((call) => call.method === "POST").map((call) => call.body);

      const tokens = within(section("Project tokens")).getByRole("table", { name: "API tokens" });
      expect(within(tokens).getByText("pagerduty").closest("tr")).toHaveTextContent("responsible: Ana Example");
      expect(within(tokens).getByText("ci").closest("tr")).not.toHaveTextContent("responsible");

      // Left at the project's owners, nothing is sent.
      fireEvent.click(within(section("Project tokens")).getByRole("button", { name: "New token" }));
      let form = screen.getByRole("dialog", { name: "New token" });
      const choice = within(form).getByLabelText("Responsible for the work it files");
      await within(choice).findByRole("option", { name: "Ana Example" });
      expect(choice).toHaveValue("");
      expect(within(choice).getAllByRole("option")[0]).toHaveTextContent("The project's owners");
      fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "bot" } });
      fireEvent.click(within(form).getByRole("button", { name: "Create token" }));
      fireEvent.click(await screen.findByRole("button", { name: "Done" }));
      expect(posted()).toEqual([{ name: "bot", scopes: ["intake"] }]);

      fireEvent.click(within(section("Project tokens")).getByRole("button", { name: "New token" }));
      form = screen.getByRole("dialog", { name: "New token" });
      await within(form).findByRole("option", { name: "Ana Example" });
      fireEvent.change(within(form).getByLabelText("Responsible for the work it files"), { target: { value: "person-ana" } });
      fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "bot" } });
      fireEvent.click(within(form).getByRole("button", { name: "Create token" }));
      await screen.findByRole("dialog", { name: "Copy the secret now" });
      expect(posted()[1]).toEqual({ name: "bot", scopes: ["intake"], responsible: "person-ana" });
    });

    it("says when the browser will not copy", async () => {
      Object.defineProperty(navigator, "clipboard", {
        value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
        configurable: true,
      });
      const routes = accessRoutes();
      routes["POST /api/v1/projects/foreman/tokens"] = { ...TOKEN, secret: "fmn_x" };
      await openPage(routes);
      fireEvent.click(within(section("Project tokens")).getByRole("button", { name: "New token" }));
      fireEvent.change(screen.getByLabelText("Name"), { target: { value: "ci" } });
      fireEvent.click(screen.getByRole("button", { name: "Create token" }));
      fireEvent.click(await screen.findByRole("button", { name: "Copy secret" }));
      expect(await screen.findByText(/would not copy/)).toBeInTheDocument();
    });

    it("shows the API's refusal beside the field", async () => {
      const routes = accessRoutes();
      routes["POST /api/v1/projects/foreman/tokens"] = reply(400, {
        error: "An API token needs a name.",
        code: "invalid_request",
        field: "name",
      });
      await openPage(routes);
      fireEvent.click(within(section("Project tokens")).getByRole("button", { name: "New token" }));
      fireEvent.change(screen.getByLabelText("Name"), { target: { value: "ci" } });
      fireEvent.click(screen.getByRole("button", { name: "Create token" }));
      expect(await screen.findByText("An API token needs a name.")).toBeInTheDocument();
      expect(screen.queryByRole("dialog", { name: "Copy the secret now" })).toBeNull();
    });

    it("asks before revoking, then revokes through the API and reloads", async () => {
      let revoked = false;
      const routes = accessRoutes();
      routes["GET /api/v1/tokens"] = () => ({
        tokens: [revoked ? { ...TOKEN, active: false, revoked_at: "2026-11-11T09:00:00Z" } : TOKEN],
        scopes: ["intake"],
      });
      routes["POST /api/v1/tokens/tok-1/revoke"] = () => {
        revoked = true;
        return { ...TOKEN, active: false };
      };
      const fetchImpl = await openPage(routes);

      fireEvent.click(screen.getByRole("button", { name: "Revoke pagerduty" }));
      const confirm = screen.getByRole("dialog", { name: "Revoke pagerduty?" });
      expect(fetchImpl.calls.some((call) => call.method === "POST")).toBe(false);
      fireEvent.click(within(confirm).getByRole("button", { name: "Cancel" }));
      expect(fetchImpl.calls.some((call) => call.method === "POST")).toBe(false);

      fireEvent.click(screen.getByRole("button", { name: "Revoke pagerduty" }));
      fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Revoke token" }));
      expect(await screen.findByText("Revoked 11 Nov")).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(fetchImpl.calls.filter((call) => call.method === "POST").map((call) => call.url)).toEqual([
        "/api/v1/tokens/tok-1/revoke",
      ]);
    });

    it("keeps the confirmation open and says why when revoking fails", async () => {
      const routes = accessRoutes();
      routes["POST /api/v1/tokens/tok-1/revoke"] = reply(404, { error: "API token not found: tok-1", code: "not_found" });
      await openPage(routes);
      fireEvent.click(screen.getByRole("button", { name: "Revoke pagerduty" }));
      fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Revoke token" }));
      expect(await screen.findByRole("alert")).toHaveTextContent("API token not found: tok-1.");
      expect(screen.getByRole("dialog", { name: "Revoke pagerduty?" })).toBeInTheDocument();
    });
  });

  describe("notification channels", () => {
    it("says so when there are none", async () => {
      renderApp("/dashboard/settings", createFakeFetch(accessRoutes({ channels: [] })));
      expect(await screen.findByText(/No channels yet/)).toBeInTheDocument();
    });

    it("lists channels without exposing the signing variable", async () => {
      await openPage();
      const channels = await waitFor(() => {
        const found = section("Notification channels");
        within(found).getByText("ops-channel");
        return found;
      });
      const row = within(channels).getByText("ops-channel").closest("tr");
      expect(within(row).getByText(CHANNEL.target)).toBeInTheDocument();
      expect(within(row).getByText(/signed/)).toBeInTheDocument();
      expect(within(row).getByText("Webhook")).toBeInTheDocument();
    });

    it("adds a channel to a project and reloads", async () => {
      let added = false;
      const routes = accessRoutes({ channels: [] });
      routes["GET /api/v1/notification-channels"] = () => ({ channels: added ? [CHANNEL] : [], kinds: ["webhook"] });
      routes["POST /api/v1/projects/other/notification-channels"] = () => {
        added = true;
        return CHANNEL;
      };
      const fetchImpl = await openPage(routes);
      await screen.findByText(/No channels yet/);

      fireEvent.click(screen.getByRole("button", { name: "Add channel" }));
      const form = await screen.findByRole("dialog", { name: "Add channel" });
      fireEvent.click(within(form).getByRole("button", { name: "Add channel" }));
      expect(within(form).getByText("A channel needs a name.")).toBeInTheDocument();
      expect(within(form).getByText("A channel needs an address.")).toBeInTheDocument();
      fireEvent.change(within(form).getByLabelText("Project"), { target: { value: "other" } });
      fireEvent.change(within(form).getByLabelText("Name"), { target: { value: "ops-channel" } });
      fireEvent.change(within(form).getByLabelText("Address"), { target: { value: CHANNEL.target } });
      fireEvent.change(within(form).getByLabelText("Environment variable with the signing key"), { target: { value: "OPS_KEY" } });
      fireEvent.click(within(form).getByRole("button", { name: "Add channel" }));

      expect(await screen.findByText(CHANNEL.target)).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(fetchImpl.calls.find((call) => call.method === "POST").body).toEqual({
        name: "ops-channel",
        url: CHANNEL.target,
        secret_env: "OPS_KEY",
      });
    });

    it("shows the API's refusal of an address beside the field", async () => {
      const routes = accessRoutes({ channels: [] });
      routes["POST /api/v1/projects/foreman/notification-channels"] = reply(400, {
        error: "A webhook destination needs an http:// or https:// URL, got 'ftp://x'.",
        code: "invalid_request",
        field: "url",
      });
      await openPage(routes);
      fireEvent.click(screen.getByRole("button", { name: "Add channel" }));
      fireEvent.change(screen.getByLabelText("Name"), { target: { value: "x" } });
      fireEvent.change(screen.getByLabelText("Address"), { target: { value: "ftp://x" } });
      fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Add channel" }));
      expect(await screen.findByText(/needs an http:\/\/ or https:\/\/ URL/)).toBeInTheDocument();
    });

    it("asks before removing, then removes through the API and reloads", async () => {
      let removed = false;
      const routes = accessRoutes();
      routes["GET /api/v1/notification-channels"] = () => ({ channels: removed ? [] : [CHANNEL], kinds: ["webhook"] });
      routes["DELETE /api/v1/notification-channels/dst-1"] = () => {
        removed = true;
        return { id: "dst-1", removed: true };
      };
      const fetchImpl = await openPage(routes);
      fireEvent.click(await screen.findByRole("button", { name: "Remove ops-channel" }));
      const confirm = screen.getByRole("dialog", { name: "Remove ops-channel?" });
      expect(fetchImpl.calls.some((call) => call.method === "DELETE")).toBe(false);
      fireEvent.click(within(confirm).getByRole("button", { name: "Remove channel" }));
      expect(await screen.findByText(/No channels yet/)).toBeInTheDocument();
    });
  });

  describe("runners and this machine", () => {
    it("shows what the server found, and the models roles ask for", async () => {
      await openPage();
      const runners = await waitFor(() => {
        const found = section("Runners");
        within(found).getByText("Claude Code");
        return found;
      });
      const claude = within(runners).getByText("Claude Code").closest("tr");
      expect(within(claude).getByText("Found")).toBeInTheDocument();
      expect(within(claude).getByText(RUNNERS[0].path)).toBeInTheDocument();
      expect(within(claude).getByText("claude-sonnet-5-5")).toBeInTheDocument();
      expect(within(claude).queryByText(/its own default/)).toBeNull();
      const codex = within(runners).getByText("Codex").closest("tr");
      expect(within(codex).getByText("Not found")).toBeInTheDocument();
      expect(within(codex).getByText(/no codex on the path/)).toBeInTheDocument();
      expect(within(codex).getByText("None named")).toBeInTheDocument();
    });

    it("shows the database, version and address the server reports", async () => {
      const fetchImpl = await openPage();
      const machine = await waitFor(() => {
        const found = section("This machine");
        within(found).getByText(MACHINE.database_path);
        return found;
      });
      expect(within(machine).getByText(MACHINE.version)).toBeInTheDocument();
      expect(within(machine).getByText(MACHINE.address)).toBeInTheDocument();
      expect(within(machine).queryByRole("button")).toBeNull();
      const urls = fetchImpl.calls.map((call) => call.url);
      expect(urls).toEqual(expect.arrayContaining(["/api/v1/runners", "/api/v1/machine"]));
    });

    it("says why a section is empty when the server cannot answer", async () => {
      const routes = accessRoutes();
      routes["GET /api/v1/runners"] = reply(500, { error: "Internal error. See the dashboard log.", code: "internal_error" });
      await openPage(routes);
      expect(await screen.findByText("Internal error. See the dashboard log.")).toBeInTheDocument();
    });
  });
});
