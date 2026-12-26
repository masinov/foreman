import { fireEvent, screen, waitFor } from "@testing-library/react";

import { paths } from "../../app/paths";
import { DEVICE_CODE, DEVICE_SIGN_IN, DEVICE_URL, NO_DEVICE_SIGN_IN } from "../../testing/accessFixture";
import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { workspaceRoutes } from "../../testing/workspaceFixture";

const GONE = reply(404, NO_DEVICE_SIGN_IN);
const SENTENCE = "There is no sign-in waiting with this code. Check it, or run `foreman login` again.";

function deviceRoutes(overrides = {}) {
  return {
    ...workspaceRoutes(),
    [`GET ${DEVICE_URL}`]: DEVICE_SIGN_IN,
    [`POST ${DEVICE_URL}/approve`]: { user_code: DEVICE_CODE, approved: true },
    [`POST ${DEVICE_URL}/deny`]: { user_code: DEVICE_CODE, approved: false },
    ...overrides,
  };
}

const posts = (fetchImpl) => fetchImpl.calls.filter((call) => call.method === "POST");

describe("Signing in the command line", () => {
  it("says which command line asks to sign in as whom, and approves it", async () => {
    const fetchImpl = createFakeFetch(deviceRoutes());
    renderApp(paths.device(DEVICE_CODE), fetchImpl);

    expect(screen.getByRole("heading", { level: 1, name: "Sign in the command line" })).toBeInTheDocument();
    expect(await screen.findByText(/wants to sign in as Ada Lovelace/)).toHaveTextContent(
      "A command line (foreman on laptop) wants to sign in as Ada Lovelace (ada). It will act as you in every project you are in.",
    );
    expect(screen.getByText(/^Code/)).toHaveTextContent(/^Code ABCD-EFGH, asked for 11 Nov( \d{4})?, \d\d:\d\d\.$/);
    expect(
      screen.getByText(/^Approve only if this is the code you see in your own terminal\./),
    ).toHaveTextContent(/ If you did not run foreman login, refuse\.$/);
    expect(document.title).toBe("Sign in the command line · Foreman");
    // An ordinary page of the dashboard: inside the shell, behind the sign-in.
    expect(screen.getByRole("navigation", { name: "Where you are" })).toHaveTextContent("Sign in the command line");
    expect(posts(fetchImpl)).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(await screen.findByText("The command line is signed in. You can close this page.")).toHaveAttribute("role", "status");
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Refuse" })).toBeNull();
    expect(posts(fetchImpl)).toEqual([{ method: "POST", url: `${DEVICE_URL}/approve`, body: undefined }]);
    const index = fetchImpl.calls.findIndex((call) => call.method === "POST");
    expect(fetchImpl.headers[index]["X-Foreman-Csrf"]).toBe("1");
  });

  it("refuses it and says so", async () => {
    const fetchImpl = createFakeFetch(deviceRoutes());
    renderApp(paths.device(DEVICE_CODE), fetchImpl);
    fireEvent.click(await screen.findByRole("button", { name: "Refuse" }));
    expect(await screen.findByText(/^You refused this sign-in\. The command line is not signed in\./)).toHaveAttribute("role", "status");
    expect(posts(fetchImpl).map((call) => call.url)).toEqual([`${DEVICE_URL}/deny`]);
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
  });

  it("shows the server's sentence for a code nobody waits with, and takes another code", async () => {
    const fetchImpl = createFakeFetch(deviceRoutes({ "GET /api/v1/auth/device/codes/WXYZ-0000": GONE }));
    renderApp(paths.device("WXYZ-0000"), fetchImpl);
    expect(await screen.findByRole("alert")).toHaveTextContent(SENTENCE);
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();

    fireEvent.change(screen.getByLabelText(/^Code/), { target: { value: ` ${DEVICE_CODE} ` } });
    fireEvent.click(screen.getByRole("button", { name: "Try this code" }));
    expect(await screen.findByText(/wants to sign in as Ada Lovelace/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(`${window.location.pathname}${window.location.search}`).toBe(`/dashboard/device?code=${DEVICE_CODE}`);
  });

  it("asks the server again when the same code is typed after a refusal", async () => {
    let waiting = false;
    const fetchImpl = createFakeFetch(deviceRoutes({ [`GET ${DEVICE_URL}`]: () => (waiting ? DEVICE_SIGN_IN : GONE) }));
    renderApp(paths.device(DEVICE_CODE), fetchImpl);
    await screen.findByRole("alert");
    waiting = true;
    fireEvent.change(screen.getByLabelText(/^Code/), { target: { value: DEVICE_CODE } });
    fireEvent.click(screen.getByRole("button", { name: "Try this code" }));
    expect(await screen.findByRole("button", { name: "Approve" })).toBeInTheDocument();
  });

  it("takes the buttons away when the code runs out before the answer is sent", async () => {
    renderApp(paths.device(DEVICE_CODE), createFakeFetch(deviceRoutes({ [`POST ${DEVICE_URL}/approve`]: GONE })));
    fireEvent.click(await screen.findByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(SENTENCE);
    await waitFor(() => expect(screen.queryByRole("button", { name: "Approve" })).toBeNull());
    expect(screen.getByLabelText(/^Code/)).toBeInTheDocument();
  });

  it("keeps the question with the server's sentence when the answer could not be taken", async () => {
    const routes = deviceRoutes({ [`POST ${DEVICE_URL}/deny`]: reply(500, { error: "Foreman could not save this", code: "internal" }) });
    renderApp(paths.device(DEVICE_CODE), createFakeFetch(routes));
    fireEvent.click(await screen.findByRole("button", { name: "Refuse" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Foreman could not save this.");
    expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
  });

  it("asks for the code when the address has none, and asks the server nothing about it", async () => {
    const fetchImpl = createFakeFetch(deviceRoutes());
    renderApp(paths.device(), fetchImpl);
    expect(screen.getByText(/in your terminal and type the code it shows/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    expect(screen.getByText("Enter the code your terminal shows.")).toBeInTheDocument();
    expect(fetchImpl.calls.some((call) => call.url.includes("/auth/device"))).toBe(false);

    fireEvent.change(screen.getByLabelText(/^Code/), { target: { value: "abcd-efgh" } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    // The code goes as typed: the server reads it in either case.
    await waitFor(() => expect(window.location.search).toBe("?code=abcd-efgh"));
    expect(fetchImpl.calls.some((call) => call.url === "/api/v1/auth/device/codes/abcd-efgh")).toBe(true);
  });

  it("shows the sign-in first to somebody who is not signed in, and comes back to the same code", async () => {
    const open = deviceRoutes();
    const state = { signedIn: false };
    const routes = {};
    for (const [key, answer] of Object.entries(open)) {
      routes[key] = () => (state.signedIn ? answer : reply(401, { error: "Sign in to use the dashboard.", code: "unauthorized" }));
    }
    routes["POST /api/v1/auth/sign-in"] = () => {
      state.signedIn = true;
      return open["GET /api/v1/session"];
    };
    renderApp(paths.device(DEVICE_CODE), createFakeFetch(routes));

    expect(await screen.findByRole("heading", { level: 1, name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Approve" })).toBeNull();
    expect(window.location.search).toBe(`?code=${DEVICE_CODE}`);
    fireEvent.change(screen.getByLabelText(/^Login/), { target: { value: "ada" } });
    fireEvent.change(screen.getByLabelText(/^Password/), { target: { value: "long enough password" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText(/wants to sign in as Ada Lovelace/)).toBeInTheDocument();
    expect(`${window.location.pathname}${window.location.search}`).toBe(`/dashboard/device?code=${DEVICE_CODE}`);
    expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
  });
});
