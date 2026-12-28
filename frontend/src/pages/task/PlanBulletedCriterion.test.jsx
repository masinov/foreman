// FOR-128 review, kept by FOR-140: a criterion the planner copied with its
// bullet or number keeps its check on the task page, as the engine matches it.
import { describe, expect, it } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { Criteria } from "./Criteria";
import { criterionKey } from "./Plan";
import table from "../../testing/criterionKeys.json";

describe("A criterion the planner copied with its bullet", () => {
  it.each(["- A blank title is refused", "* A blank title is refused", "1. A blank title is refused"])(
    "keeps its check, as the engine matches it: %s",
    (criterion) => {
      const plan = {
        criteria: [{ criterion, check: "test", how: "tests/test_a.py::test_blank", origin: "filed" }],
        expected_files: [],
      };
      render(<Criteria task={{ plan, acceptance_criteria: "- A blank title is refused\n- Another" }} />);
      const items = within(screen.getAllByRole("list")[0]).getAllByRole("listitem").map((li) => li.textContent);
      expect(items[0]).toContain("test_blank");
    },
  );
});

describe("criterionKey agrees with the engine on the shared table", () => {
  // tests/test_criterion_keys.py checks the engine on the same table.
  it.each(table.cases.map((c) => [c.text, c.key]))("%j makes %j", (text, key) => {
    expect(criterionKey(text)).toBe(key);
  });
});
