import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { Criteria } from "./Criteria";

const plan = {
  criteria: [
    { criterion: "Duration is reported", check: "test", how: "tests/test_report.py::test_duration", added: false, origin: "filed" },
  ],
  expected_files: [],
};

describe("FOR-121 review: the criteria list never hides a criterion", () => {
  it("a criterion a person added after the plan is still shown", () => {
    const task = { plan, acceptance_criteria: "- Duration is reported\n- A person added this later" };
    render(<Criteria task={task} />);
    expect(screen.queryByText(/A person added this later/)).not.toBeNull();
  });
  it("a filed criterion the plan left out is still shown", () => {
    const task = { plan, acceptance_criteria: "- Duration is reported\n- Errors name the file" };
    render(<Criteria task={task} />);
    expect(screen.queryByText(/Errors name the file/)).not.toBeNull();
  });
});
