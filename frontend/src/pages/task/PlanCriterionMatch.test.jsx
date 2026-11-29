import { describe, expect, it } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { PlannedCriteria } from "./Plan";

describe("Planned criteria match their checks by the engine's key", () => {
  it("non-latin criteria each get only their own check", () => {
    const plan = { criteria: [
      { criterion: "空のタイトルは拒否される", check: "test", how: "tests/test_a.py::test_blank", origin: "filed" },
    ], expected_files: [] };
    const task = { plan, acceptance_criteria: "- 空のタイトルは拒否される\n- 長いタイトルは切り詰められる" };
    render(<PlannedCriteria task={task} />);
    const items = within(screen.getByRole("list")).getAllByRole("listitem").map((li) => li.textContent);
    expect(items[1]).not.toContain("test_blank");
  });
  it("opposite operators do not share a check", () => {
    const plan = { criteria: [
      { criterion: "Retries ≤ 3", check: "test", how: "tests/test_a.py::test_le", origin: "filed" },
    ], expected_files: [] };
    const task = { plan, acceptance_criteria: "- Retries ≤ 3\n- Retries ≥ 3" };
    render(<PlannedCriteria task={task} />);
    const items = within(screen.getAllByRole("list")[0]).getAllByRole("listitem").map((li) => li.textContent);
    expect(items[1]).not.toContain("test_le");
  });
});
