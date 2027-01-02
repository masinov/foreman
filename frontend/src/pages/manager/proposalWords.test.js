import { proposalOutcome, proposalRows, waitingWords } from "./proposalWords";

const names = {
  tasks: {
    t1: { key: "FOR-1", title: "One" },
    asks: { key: "FOR-3", title: "Three", question: { question: "Which store holds it?", options: ["Postgres", "A file"], step: "develop" } },
    t2: { key: "FOR-2", title: "Two", gate: { step: "merge_approval", policy: "merge_approval", approve_to: "merge", deny_to: "develop" } },
    // Created by the same proposal, named by its ref.
    schema: { key: null, title: "Schema", new: true },
  },
  findings: { f1: { key: "FOR-F1", title: "It breaks" }, f2: { key: "FOR-F2", title: "It lies" } },
  sprints: { s1: { title: "Sprint 1" }, s2: { title: "Sprint 2" }, next: { title: "Sprint 3", new: true } },
};

const rows = (operations, leaves = []) =>
  proposalRows({ operations, leaves, names }).map(({ term, task, finding, text, quiet }) => {
    const named = task || finding;
    return [term, named ? `${named.key} ${named.title}` : null, text ?? null, Boolean(quiet)];
  });

describe("a proposal in words", () => {
  it.each([
    [{ kind: "create_sprint", title: "Sprint 3" }, [["Create", null, "Sprint 3, planned", false]]],
    [{ kind: "edit_sprint", sprint_id: "s2", title: "Two", goal: "" }, [["Rename", null, "Sprint 2 to Two", false], ["Goal", null, "Sprint 2: no goal", false]]],
    [{ kind: "activate_sprint", sprint_id: "s2" }, [["Start", null, "Sprint 2", false]]],
    [{ kind: "finish_sprint", sprint_id: "s1" }, [["Finish", null, "Sprint 1", false]]],
    [{ kind: "file_task", title: "New", accept: true }, [["File", null, "New, accepted", false]]],
    [{ kind: "file_task", title: "New" }, [["File", null, "New, in the backlog", false]]],
    [
      { kind: "file_task", title: "New", rests_on: [{ path: "docs/adr/ADR-0041.md", heading: "6", commit: "abc" }, { path: "docs/spec.md", heading: "", commit: "abc" }] },
      [["File", null, "New, in the backlog", false], ["Rests on", null, "docs/adr/ADR-0041.md, 6; docs/spec.md", false]],
    ],
    [
      { kind: "edit_task", task_id: "t1", rests_on: [{ path: "docs/spec.md", heading: "", commit: "abc" }] },
      [["Change", "FOR-1 One", "its documents it rests on", false], ["Rests on", null, "docs/spec.md", false]],
    ],
    [{ kind: "edit_task", task_id: "t1", rests_on: [] }, [["Change", "FOR-1 One", "its documents it rests on", false], ["Rests on", null, "no document", false]]],
    [
      { kind: "add_task", sprint_id: "s2", title: "API", ref: "api", waits_for: ["schema"], description: "Add the route.", acceptance_criteria: "It answers 200." },
      [["Add", null, "API, to Sprint 2, after Schema", false], ["What", null, "Add the route.", false], ["Done when", null, "It answers 200.", false]],
    ],
    [{ kind: "add_task", sprint_id: "next", title: "Tokens", waits_for: ["t1"] }, [["Add", null, "Tokens, to Sprint 3, after One", false]]],
    [{ kind: "plan_tasks", task_ids: ["schema"], sprint_id: "next" }, [["Into", null, "Sprint 3", false], ["Plan in", null, "Schema", false]]],
    [{ kind: "accept_task", task_id: "schema" }, [["Accept", " Schema", null, false]]],
    [{ kind: "add_task", sprint_id: "s2", title: "Schema" }, [["Add", null, "Schema, to Sprint 2", false]]],
    [{ kind: "accept_task", task_id: "t1" }, [["Accept", "FOR-1 One", null, false]]],
    [{ kind: "decline_task", task_id: "t1", reason: "No." }, [["Decline", "FOR-1 One", null, false], ["Why", null, "No.", false]]],
    [{ kind: "plan_tasks", task_ids: ["t1", "t2"], sprint_id: "s2" }, [["Into", null, "Sprint 2", false], ["Plan in", null, "One", false], ["", null, "Two", false]]],
    [{ kind: "unplan_task", task_id: "t1" }, [["Move back", "FOR-1 One", "to the backlog", false]]],
    [{ kind: "edit_task", task_id: "t1", title: "Uno", priority: 1 }, [["Change", "FOR-1 One", "its title and priority", false], ["Title", null, "Uno", false]]],
    [
      { kind: "edit_task", task_id: "t1", description: "New body.", acceptance_criteria: "It passes." },
      [
        ["Change", "FOR-1 One", "its description and acceptance criteria", false],
        ["What", null, "New body.", false],
        ["Done when", null, "It passes.", false],
      ],
    ],
    [{ kind: "block_task", task_id: "t1", reason: "Wait." }, [["Block", "FOR-1 One", null, false], ["Why", null, "Wait.", false]]],
    [{ kind: "unblock_task", task_id: "t1" }, [["Unblock", "FOR-1 One", null, false]]],
    [{ kind: "cancel_task", task_id: "t1" }, [["Cancel", "FOR-1 One", null, false]]],
    [
      { kind: "complete_task", task_id: "t1", reason: "Merged by hand." },
      [["Mark done", "FOR-1 One", "by hand, without running its remaining steps", false], ["Why", null, "Merged by hand.", false]],
    ],
    [{ kind: "reopen_task", task_id: "t1" }, [["Reopen", "FOR-1 One", "its steps start over", false]]],
    [
      { kind: "edit_task", task_id: "t1", priority: 3, depends_on_task_ids: [] },
      [["Change", "FOR-1 One", "its priority and dependencies", false]],
    ],
    [{ kind: "send_back", task_id: "t1", guidance: "More tests." }, [["Send back", "FOR-1 ", "One", false], ["Guidance", null, "More tests.", false]]],
    [
      { kind: "send_back", task_id: "t2", guidance: "More tests." },
      [["Send back", "FOR-2 ", "to Develop, in place of approving the merge", false], ["Guidance", null, "More tests.", false]],
    ],
    [{ kind: "approve_gate", task_id: "t1" }, [["Approve", "FOR-1 ", "One", false]]],
    [{ kind: "approve_gate", task_id: "t2" }, [["Approve", "FOR-2 ", "the merge", false], ["Then", null, "Merge, when the engine runs", false]]],
    [
      { kind: "answer_question", task_id: "asks", about: "work", option: 2, question_run_id: "r1" },
      [
        ["Answer", "FOR-3 Three", null, false],
        ["Question", null, "Which store holds it?", false],
        ["With", null, "Option 2: A file", false],
        ["About", null, "how the work is done", false],
      ],
    ],
    [
      { kind: "answer_question", task_id: "asks", about: "product", option: 1, text: " Version 16. " },
      [
        ["Answer", "FOR-3 Three", null, false],
        ["Question", null, "Which store holds it?", false],
        ["With", null, "Option 1: Postgres", false],
        ["Adding", null, "Version 16.", false],
        ["About", null, "what the product does", false],
      ],
    ],
    [
      { kind: "answer_question", task_id: "t1", about: "product", text: "Neither." },
      [["Answer", "FOR-1 One", null, false], ["With", null, "Neither.", false], ["About", null, "what the product does", false]],
    ],
    [
      { kind: "accept_findings", finding_ids: ["f1", "f2"], title: "Make it honest" },
      [["Accept", "FOR-F1 It breaks", null, false], ["", "FOR-F2 It lies", null, false], ["Into", null, "a new fix task in the backlog", false], ["Title", null, "Make it honest", false]],
    ],
    [
      { kind: "decline_findings", finding_ids: ["f1", "f2"], reason: "By design." },
      [["Decline", "FOR-F1 It breaks", null, false], ["", "FOR-F2 It lies", null, false], ["Why", null, "By design.", false]],
    ],
  ])("says %j", (operation, expected) => {
    expect(rows([operation])).toEqual(expected);
  });

  it("names a gate without a policy by its step", () => {
    const gated = { tasks: { t: { key: "K-1", title: "T", gate: { step: "sign_off", policy: null, approve_to: null, deny_to: "develop" } } } };
    expect(proposalRows({ operations: [{ kind: "approve_gate", task_id: "t" }], names: gated })).toEqual([{ term: "Approve", task: { key: "K-1", title: "" }, text: "sign off" }]);
  });

  it("says what it leaves, quietly, and repeats a verb only once", () => {
    expect(rows([{ kind: "cancel_task", task_id: "t1" }, { kind: "cancel_task", task_id: "t2" }], ["t1"])).toEqual([
      ["Cancel", "FOR-1 One", null, false],
      ["", "FOR-2 Two", null, false],
      ["Leave", null, "One", true],
    ]);
  });

  it("falls back to the id when a task was not named", () => {
    expect(proposalRows({ operations: [{ kind: "accept_task", task_id: "ghost" }], names: {} })[0].task).toEqual({ key: "ghost", title: "" });
    expect(proposalRows({ operations: [], leaves: ["ghost"], names: {} })[0].task).toEqual({ key: "ghost", title: "" });
  });

  it("says that the manager in charge applied it and for whom, and what made one wait", () => {
    const applied = { state: "confirmed", decided_by: "agent:manager", on_behalf_of: "olga", outcome: { sentence: "Applied 1 operation." } };
    expect(proposalOutcome(applied)).toEqual({ tone: "applied", text: "Applied by the manager, in charge, for olga. Applied 1 operation." });
    expect(waitingWords(applied)).toBeNull();
    expect(waitingWords({ state: "proposed", waits: null })).toBeNull();
    expect(waitingWords({ state: "proposed", waits: { index: 0, why: "A person cancels.", sentence: "It waits for a person." } })).toBe("It waits for a person.");
    // Decided since: what had made it wait is over.
    expect(waitingWords({ state: "declined", waits: { sentence: "It waits for a person." } })).toBeNull();
  });

  it("closes by state", () => {
    expect(proposalOutcome({ state: "proposed" })).toBeNull();
    expect(proposalOutcome({ state: "confirmed", decided_by: "ada", outcome: { sentence: "Applied 1 operation." } })).toEqual({ tone: "applied", text: "Confirmed by ada. Applied 1 operation." });
    expect(proposalOutcome({ state: "declined", decided_by: null })).toEqual({ tone: "declined", text: "Declined. Nothing was changed." });
    expect(proposalOutcome({ state: "failed", outcome: { sentence: "Operation 1 of 1 was refused: x. Nothing was applied." } })).toEqual({
      tone: "failed",
      text: "Not applied. Operation 1 of 1 was refused: x. Nothing was applied.",
    });
  });
});
