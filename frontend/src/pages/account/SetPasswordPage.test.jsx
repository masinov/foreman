import { fireEvent, screen, waitFor } from "@testing-library/react";

import { paths } from "../../app/paths";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { SESSION, workspaceRoutes } from "../../testing/workspaceFixture";

const LINK = "/api/v1/auth/password-links/s3-cret";
const DEAD = reply(404, {
  error: "This link has been used or has expired. Ask an administrator for a new one.",
  code: "not_found",
});
const REFUSAL = reply(401, { error: "Sign in to use the dashboard.", code: "unauthorized" });

/** A server where nobody is signed in until the password is set. */
function signedOutRoutes(overrides = {}) {
  const open = workspaceRoutes();
  const state = { signedIn: false };
  const routes = {};
  for (const [key, answer] of Object.entries(open)) routes[key] = () => (state.signedIn ? answer : REFUSAL);
  routes[`GET ${LINK}`] = { login: "ada", name: "Ada Lovelace", has_password: false };
  routes[`POST ${LINK}`] = () => {
    state.signedIn = true;
    return SESSION;
  };
  return Object.assign(routes, overrides);
}

function fill(password, repeat = password) {
  fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: password } });
  fireEvent.change(screen.getByLabelText(/^Repeat password/), { target: { value: repeat } });
  fireEvent.click(screen.getByRole("button", { name: "Set password" }));
}

describe("Setting a password from a link", () => {
  it("says who the link is for without being signed in, and asks for nothing else", async () => {
    const fetchImpl = createFakeFetch(signedOutRoutes());
    renderApp(paths.setPassword("s3-cret"), fetchImpl);
    expect(screen.getByRole("heading", { level: 1, name: "Set your password" })).toBeInTheDocument();
    expect(await screen.findByText(/Set the password for Ada Lovelace \(/)).toHaveTextContent(
      "Set the password for Ada Lovelace (ada).",
    );
    expect(screen.getByLabelText(/^Password/)).toHaveAttribute("autocomplete", "new-password");
    expect(screen.getByLabelText(/^Repeat password/)).toHaveAttribute("autocomplete", "new-password");
    expect(document.title).toBe("Set your password · Foreman");
    // Outside the sign-in and the shell: no sign-in page, no breadcrumb, one request.
    expect(screen.queryByRole("heading", { name: "Sign in" })).toBeNull();
    expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).toBeNull();
    expect(fetchImpl.calls).toEqual([{ method: "GET", url: LINK, body: undefined }]);
  });

  it("says so when the link replaces a password", async () => {
    const routes = signedOutRoutes({ [`GET ${LINK}`]: { login: "ada", name: "Ada Lovelace", has_password: true } });
    renderApp(paths.setPassword("s3-cret"), createFakeFetch(routes));
    expect(await screen.findByText(/It replaces the one you have now\./)).toBeInTheDocument();
  });

  it("refuses in the page a password that is too short or not repeated the same", async () => {
    const fetchImpl = createFakeFetch(signedOutRoutes());
    renderApp(paths.setPassword("s3-cret"), fetchImpl);
    await screen.findByText(/Set the password for/);

    fill("too short");
    expect(screen.getByText("A password is at least 10 characters.")).toBeInTheDocument();
    fill("long enough password", "long enough passw0rd");
    expect(screen.getByText("The two passwords are not the same.")).toBeInTheDocument();
    expect(screen.queryByText("A password is at least 10 characters.")).toBeNull();
    expect(fetchImpl.calls.filter((call) => call.method === "POST")).toEqual([]);
  });

  it("sets the password and goes to the workspace, signed in", async () => {
    const fetchImpl = createFakeFetch(signedOutRoutes());
    renderApp(paths.setPassword("s3-cret"), fetchImpl);
    await screen.findByText(/Set the password for/);
    fill("long enough password");

    expect(await screen.findByRole("region", { name: /Needs you/ })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/dashboard");
    expect(screen.queryByRole("heading", { name: "Sign in" })).toBeNull();
    const index = fetchImpl.calls.findIndex((call) => call.method === "POST");
    expect(fetchImpl.calls[index]).toEqual({ method: "POST", url: LINK, body: { password: "long enough password" } });
    expect(fetchImpl.headers[index]["X-Foreman-Csrf"]).toBe("1");
  });

  it("shows the server's sentence under the password when the server finds it too short", async () => {
    const routes = signedOutRoutes({
      [`POST ${LINK}`]: reply(400, { error: "A password is at least 12 characters.", code: "invalid_request", field: "password" }),
    });
    renderApp(paths.setPassword("s3-cret"), createFakeFetch(routes));
    await screen.findByText(/Set the password for/);
    fill("long enough");
    expect(await screen.findByText("A password is at least 12 characters.")).toBeInTheDocument();
    expect(screen.getByLabelText(/^Password/)).toHaveAttribute("aria-invalid", "true");
    expect(window.location.pathname).toBe("/dashboard/set-password/s3-cret");
  });

  it("shows the server's sentence and no form for a link that is used, expired or unknown", async () => {
    renderApp(paths.setPassword("s3-cret"), createFakeFetch(signedOutRoutes({ [`GET ${LINK}`]: DEAD })));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This link has been used or has expired. Ask an administrator for a new one.",
    );
    expect(screen.queryByLabelText(/^Password/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Set password" })).toBeNull();
    expect(screen.getByRole("link", { name: "Go to sign in" })).toHaveAttribute("href", "/dashboard");
  });

  it("takes the form away when the link dies before the password is sent", async () => {
    renderApp(paths.setPassword("s3-cret"), createFakeFetch(signedOutRoutes({ [`POST ${LINK}`]: DEAD })));
    await screen.findByText(/Set the password for/);
    fill("long enough password");
    expect(await screen.findByRole("alert")).toHaveTextContent("This link has been used or has expired.");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Set password" })).toBeNull());
  });
});
