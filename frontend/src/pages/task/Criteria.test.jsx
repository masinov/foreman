import { describe, expect, it } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { Criteria } from "./Criteria";

const CRITERIA = "- The result is reported\n- `foreman report` says how long\n- The wording is plain\n- A person added this";

/** A review that ran at `minute` and gave each criterion of `words` its status. */
const review = (id, minute, words) => ({
  id,
  commit_sha: "b232eb1" + "0".repeat(33),
  started_at: `2026-12-28T10:${minute}:00Z`,
  record: {
    kind: "review_verdict",
    fields: { criteria: Object.entries(words).map(([criterion, status]) => ({ criterion, status, evidence: "Read." })), findings: [] },
  },
});

const LATEST = review("r2", "30", {
  "The result is reported.": "verified",
  "foreman report says how long": "not_verified",
  "The wording is plain": "judgement",
});

function show(task, checks = null) {
  render(<Criteria task={{ status: "in_progress", acceptance_criteria: CRITERIA, runs: [], ...task }} checks={checks} />);
  return screen.getByRole("region", { name: /^Acceptance criteria/ });
}

const items = (region) => within(region).getAllByRole("listitem").map((item) => item.textContent);

describe("the acceptance criteria", () => {
  it("have the latest review's word beside each it names, and none beside the others", () => {
    const first = review("r1", "10", { "The result is reported": "not_verified", "A person added this": "verified" });
    const region = show({ runs: [LATEST, first] });
    expect(items(region)).toEqual([
      "The result is reportedVerified",
      "2foreman report says how longNot verified",
      "3The wording is plainReviewer's judgement",
      "4A person added this",
    ]);
    expect(region).toHaveTextContent("1 of 4 verified");
  });

  it("are counted, with no word of a review, until one has judged them", () => {
    const region = show({});
    expect(region).toHaveTextContent(/^Acceptance criteria\s*4/);
    expect(region).not.toHaveTextContent(/verified/i);
  });

  it("say which commit was reviewed once the branch has moved, and not on a finished task", () => {
    const checks = { claims: { reviews: [{ run_id: "r2", commit: LATEST.commit_sha, current: false }] } };
    expect(show({ runs: [LATEST] }, checks)).toHaveTextContent("at b232eb1, the branch has moved since");
    document.body.innerHTML = "";
    expect(show({ status: "done", runs: [LATEST] }, checks)).not.toHaveTextContent("moved");
  });

  it("say that none were filed", () => {
    const region = show({ acceptance_criteria: "" });
    expect(region).toHaveTextContent("No acceptance criteria were filed.");
    expect(within(region).queryByRole("list")).toBeNull();
  });
});
