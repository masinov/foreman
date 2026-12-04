import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../testing/fakeApi";
import { accessRoutes } from "../testing/accessFixture";
import { workspaceRoutes } from "../testing/workspaceFixture";

function trigger(name) {
  return within(screen.getByRole("banner")).findByRole("button", { name: new RegExp(`^You: ${name}`) });
}

/** Stand in for `window.location` so a reload can be seen; returns how to put it back. */
function watchReload() {
  const reload = vi.fn();
  const original = window.location;
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { ...original, pathname: original.pathname, reload },
  });
  return { reload, restore: () => Object.defineProperty(window, "location", { configurable: true, value: original }) };
}

describe("The user menu", () => {
  it("shows who is signed in, at the right end of the bar", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    const button = await trigger("Ada Lovelace");
    expect(button).toHaveTextContent("Ada Lovelace");
    expect(button).toHaveAttribute("aria-haspopup", "menu");
    const right = document.querySelector(".topbar__right");
    expect(right.lastElementChild).toContainElement(button);
  });

  it.each([
    ["a project page", "/dashboard/projects/foreman"],
    ["the workspace settings", "/dashboard/settings"],
    ["a page that does not exist", "/dashboard/nowhere"],
  ])("is on %s", async (_, path) => {
    renderApp(path, createFakeFetch(accessRoutes()));
    expect(await trigger("Ada Lovelace")).toBeInTheDocument();
  });

  it("opens from the keyboard, links to workspace settings and offers to sign out", async () => {
    renderApp("/dashboard", createFakeFetch(workspaceRoutes()));
    const button = await trigger("Ada Lovelace");
    button.focus();
    fireEvent.keyDown(button, { key: "ArrowDown" });
    const menu = screen.getByRole("menu", { name: "You" });
    const items = within(menu).getAllByRole("menuitem");
    expect(items.map((item) => item.textContent)).toEqual(["Workspace settings", "Sign out"]);
    expect(items[0]).toHaveFocus();
    expect(items[0]).toHaveAttribute("href", "/dashboard/settings");
    fireEvent.keyDown(menu, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();
    expect(button).toHaveFocus();
  });

  it("goes to workspace settings when chosen", async () => {
    renderApp("/dashboard", createFakeFetch(accessRoutes()));
    fireEvent.click(await trigger("Ada Lovelace"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Workspace settings" }));
    expect(window.location.pathname).toBe("/dashboard/settings");
    expect(await screen.findByRole("heading", { name: "Workspace settings", level: 1 })).toBeInTheDocument();
  });

  it("signs out by ending the session on the server, then loading the page again", async () => {
    const { reload, restore } = watchReload();
    try {
      let signedOut = false;
      const fetchImpl = createFakeFetch({
        ...workspaceRoutes(),
        "POST /api/v1/auth/sign-out": () => {
          // The page must not load again before the server has answered.
          expect(reload).not.toHaveBeenCalled();
          signedOut = true;
          return { signed_out: true };
        },
      });
      renderApp("/dashboard", fetchImpl);
      fireEvent.click(await trigger("Ada Lovelace"));
      const menu = await screen.findByRole("menu", { name: "You" });
      fireEvent.click(within(menu).getByRole("menuitem", { name: "Sign out" }));
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
      expect(signedOut).toBe(true);
      const index = fetchImpl.calls.findIndex((call) => call.url === "/api/v1/auth/sign-out");
      expect(fetchImpl.calls[index]).toEqual({ method: "POST", url: "/api/v1/auth/sign-out", body: undefined });
      expect(fetchImpl.headers[index]["X-Foreman-Csrf"]).toBe("1");
    } finally {
      restore();
    }
  });

  it("still offers workspace settings and Sign out when the session cannot be read", async () => {
    const { reload, restore } = watchReload();
    try {
      renderApp(
        "/dashboard",
        createFakeFetch({
          ...workspaceRoutes(),
          "GET /api/v1/session": reply(500, { error: "Internal error. See the dashboard log.", code: "internal_error" }),
          "POST /api/v1/auth/sign-out": { signed_out: true },
        }),
      );
      const button = await waitFor(() =>
        within(screen.getByRole("banner")).getByRole("button", { name: "You: Workspace settings, sign out" }),
      );
      expect(button).toHaveTextContent("You");
      fireEvent.click(button);
      const menu = screen.getByRole("menu", { name: "You" });
      expect(within(menu).getByRole("menuitem", { name: "Workspace settings" })).toHaveAttribute("href", "/dashboard/settings");
      fireEvent.click(within(menu).getByRole("menuitem", { name: "Sign out" }));
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    } finally {
      restore();
    }
  });
});
