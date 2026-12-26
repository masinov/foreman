import { readFileSync } from "node:fs";
import { join } from "node:path";

import { fireEvent, render, screen } from "@testing-library/react";

import { RouterProvider } from "../app/router";
import { Tabs } from "./Tabs";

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

  it("draws the full-width line under the tabs themselves, so controls on a row of their own go under it (FOR-F420)", () => {
    const css = readFileSync(join(process.cwd(), "src", "styles", "ui.css"), "utf8");
    // The row of tabs has the line itself, not only the block that holds the controls too.
    expect(css).toMatch(/\n\.tabs__nav,\n\.tabs__controls\s*\{[^}]*border-bottom: var\(--line-width\) solid var\(--color-line-frame\);/);
    expect(css.match(/\n\.tabs\s*\{([^}]*)\}/)[1]).not.toContain("border");
    // And the current tab's underline sits on it.
    expect(css).toMatch(/\n\.tabs__link--current::after\s*\{[^}]*bottom: calc\(-1 \* var\(--line-width\)\);/);
  });
});
