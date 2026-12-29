import { readFileSync } from "node:fs";
import { join } from "node:path";

import React, { useState } from "react";

import { fireEvent, render, screen, within } from "@testing-library/react";

import { RouterProvider } from "../app/router";
import { TabControls, Tabs, TabSlot } from "./Tabs";

const items = [
  { href: "/dashboard/projects/p", label: "Sprints" },
  { href: "/dashboard/projects/p/backlog", label: "Backlog" },
  { href: "/dashboard/projects/p/activity", label: "Activity" },
];

describe("Tabs", () => {
  it("renders real links and marks the current one", () => {
    window.history.replaceState({}, "", "/dashboard/projects/p/backlog");
    render(
      <RouterProvider browser={window}>
        <Tabs label="Project" items={items} />
      </RouterProvider>,
    );
    expect(screen.getByRole("navigation", { name: "Project" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sprints" })).toHaveAttribute("href", "/dashboard/projects/p");
    expect(screen.getByRole("link", { name: "Backlog" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Backlog" })).toHaveClass("tabs__link--current");
    expect(screen.getByRole("link", { name: "Sprints" })).not.toHaveAttribute("aria-current");
  });

  it("moves the current tab when one is followed", () => {
    window.history.replaceState({}, "", "/dashboard/projects/p");
    render(
      <RouterProvider browser={window}>
        <Tabs label="Project" items={items} />
      </RouterProvider>,
    );
    fireEvent.click(screen.getByRole("link", { name: "Activity" }));
    expect(window.location.pathname).toBe("/dashboard/projects/p/activity");
    expect(screen.getByRole("link", { name: "Activity" })).toHaveAttribute("aria-current", "page");
  });

  it("keeps a tab's controls beside the tabs, outside their list", () => {
    window.history.replaceState({}, "", "/dashboard/projects/p");
    render(
      <RouterProvider browser={window}>
        <Tabs label="Project" items={items} controls={<button type="button">New task</button>} />
      </RouterProvider>,
    );
    const nav = screen.getByRole("navigation", { name: "Project" });
    const button = screen.getByRole("button", { name: "New task" });
    expect(nav).not.toContainElement(button);
    expect(nav.parentElement).toContainElement(button);
  });

  it("has how many things in a tab wait for a person as the bar's entry has it, beside the count", () => {
    render(
      <RouterProvider browser={window}>
        <Tabs label="Backlog" items={[{ href: "/a", label: "Tasks", count: 13, waiting: 0 }, { href: "/b", label: "Findings", count: 9, waiting: 4 }]} />
      </RouterProvider>,
    );
    expect(screen.getByRole("link", { name: "Tasks 13" })).toBeInTheDocument();
    expect(within(screen.getByRole("link", { name: "Findings 9 4" })).getByText("4")).toHaveClass("waiting");
  });

  it("puts the controls that the open tab brings on the tabs' line", () => {
    function Page() {
      const [slot, setSlot] = useState(null);
      return (
        <RouterProvider browser={window}>
          <Tabs label="Project" items={items} slot={setSlot} />
          <TabSlot.Provider value={slot}>
            <main>
              <TabControls>
                <button type="button">New role</button>
              </TabControls>
            </main>
          </TabSlot.Provider>
        </RouterProvider>
      );
    }
    render(<Page />);
    const button = screen.getByRole("button", { name: "New role" });
    expect(screen.getByRole("navigation", { name: "Project" }).parentElement).toContainElement(button);
    expect(screen.getByRole("main")).toBeEmptyDOMElement();
  });

  it("draws the full-width line under the tabs themselves, so controls on a row of their own go under it (FOR-F420)", () => {
    const css = readFileSync(join(process.cwd(), "src", "styles", "ui.css"), "utf8");
    // The row of tabs has the line itself, not only the block that holds the controls too.
    expect(css).toMatch(/\n\.tabs__nav,\n\.tabs__controls\s*\{[^}]*border-bottom: var\(--line-width\) solid var\(--color-line\);/);
    expect(css.match(/\n\.tabs\s*\{([^}]*)\}/)[1]).not.toContain("border");
    // And the current tab's underline sits on it.
    expect(css).toMatch(/\n\.tabs__link--current::after\s*\{[^}]*bottom: calc\(-1 \* var\(--line-width\)\);/);
  });
});
