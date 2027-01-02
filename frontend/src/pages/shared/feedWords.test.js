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
