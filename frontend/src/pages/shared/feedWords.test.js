import { render } from "@testing-library/react";

import { jobNames, mergedWith } from "./ciWords";
import { describeActivity } from "./feedWords";

const decided = (kind, more = {}) => ({
  source: "decision",
  id: "proposal-1-0",
  kind: `decided.${kind}`,
  actor: "manager",
  on_behalf_of: "olga",
  mandate_id: "mandate-1",
  task_id: "t1",
  task_key: "FOR-1",
  task_title: "Import the file",
  detail: "The importer needs it first.",
  ...more,
});

describe("what the manager in charge did, in Activity", () => {
  it.each([
    ["edit_task", "Order changed"],
    ["block_task", "Blocked"],
    ["unblock_task", "Unblocked"],
    ["send_back", "Sent back"],
    ["answer_question", "Answered"],
    ["plan_tasks", "Planned into the sprint"],
    ["file_task", "Filed"],
  ])("%s: what, why, by the manager and for whom", (kind, words) => {
    const row = describeActivity(decided(kind));
    expect(row).toMatchObject({ words, why: "The importer needs it first.", key: "FOR-1", by: "Manager, for olga" });
    expect(row.byTitle).toContain("mandate-1");
  });

  it("says a finding or a sprint it decided the same way", () => {
    const finding = { source: "finding", kind: "finding.declined", finding_key: "FOR-F1", finding_title: "It lies", project_id: "p" };
    expect(describeActivity(decided("x", finding))).toMatchObject({ words: "Finding declined", by: "Manager, for olga" });
    expect(describeActivity(decided("x", { source: "milestone", kind: "sprint_started", task_id: null, sprint_id: "s2" }))).toMatchObject({
      words: "Sprint started",
      by: "Manager, for olga",
    });
  });

  it("says why it unblocked a task, in a sprint's Activity, and for a person what the block was", () => {
    const event = (actor) => describeActivity({ source: "event", kind: "human.task_unblocked", actor, detail: "The schema landed." });
    expect(event("Manager")).toMatchObject({ words: "Unblocked", why: "The schema landed.", by: "Manager" });
    expect(event("olga")).toMatchObject({ words: "Unblocked, was blocked", by: "olga" });
  });

  it("says who put it in charge, and who or what ended that", () => {
    const event = (kind, actor) => describeActivity({ source: "mandate", kind, actor, detail: "Ship the importer.", mandate_id: "mandate-1" });
    expect(event("mandate.given", "olga")).toMatchObject({ words: "Manager put in charge", why: "Ship the importer.", by: "olga", byTitle: null });
    expect(event("mandate.changed", "root")).toMatchObject({ words: "What the manager may do changed", by: "root" });
    expect(event("mandate.ended", "foreman")).toMatchObject({ words: "Manager no longer in charge", by: "Foreman" });
  });
});

describe("CI on the default branch, in Activity", () => {
  it.each([
    ["ci.failed", "foreman", "CI failed at abc1234", "failed", "Foreman"],
    ["ci.passed_again", "foreman", "CI passed again at abc1234", "idle", "Foreman"],
    ["ci.put_aside", "olga", "CI put aside at abc1234", "idle", "olga"],
  ])("%s", (kind, actor, words, tone, by) => {
    const row = describeActivity({ source: "ci", kind, actor, commit_sha: "abc1234def", detail: '"tests"', task_id: "t", task_key: "FOR-12", task_title: "Add a cart" });
    expect(render(row.words).container).toHaveTextContent(words);
    expect(row).toMatchObject({ tone, by, why: '"tests"', key: "FOR-12", href: "/dashboard/tasks/t" });
  });

  it("names the first few jobs and tasks, and counts the rest", () => {
    const of = (count, make) => Array.from({ length: count }, (_, index) => make(index + 1));
    const jobs = (count) => of(count, (n) => ({ name: `j${n}` }));
    expect([0, 1, 2, 5].map((count) => jobNames(jobs(count)))).toEqual(["A job", '"j1"', '"j1" and "j2"', '"j1", "j2", "j3" and 2 more']);
    const tasks = (count) => of(count, (n) => ({ task_key: `T-${n}`, title: "x" }));
    expect([0, 1, 4].map((count) => mergedWith(tasks(count)))).toEqual(["No task was merged with it", "Merged with T-1 x", "Merged with T-1 x, T-2 x, T-3 x and 1 more"]);
  });
});
