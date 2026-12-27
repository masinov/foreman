import { describe, expect, it } from "vitest";

import { narrate, ownWords, sayEntry, shortPath } from "./runWords";

const at = "2026-11-12T18:27:39Z";
const entry = (kind, data, text = "") => ({ at, kind, text, data });

describe("what a run recorded, in words", () => {
  it("says what the agent did with what it ran or opened beside it", () => {
    expect(sayEntry(entry("agent.command", { command: "npm test", cwd: "/w" }))).toEqual({ says: "Ran", mono: "npm test" });
    expect(
      sayEntry(entry("agent.file_change", { tool: "Read", path: "/repo/.foreman/worktrees/FOR-38/frontend/src/a.js" })),
    ).toEqual({ says: "Read", mono: "frontend/src/a.js" });
    expect(sayEntry(entry("agent.file_change", { tool: "Edit", path: "docs/x.md" })).says).toBe("Edited");
    expect(sayEntry(entry("agent.tool_use", { tool: "Grep", input: { pattern: "shortSha", path: "/r/worktrees/K/src" } }))).toEqual({
      says: "Searched for",
      mono: "shortSha in src",
    });
    // What a tool was given shows as its values, never as JSON.
    expect(sayEntry(entry("agent.tool_use", { tool: "WebFetch", input: { url: "https://example.com" } }))).toEqual({
      says: "Used WebFetch",
      mono: "https://example.com",
    });
  });

  it("says what a step froze, and a frozen file a later step changed", () => {
    expect(sayEntry(entry("engine.files_frozen", { step: "plan", count: 3, files: ["a", "b", "c"], commit: "abc1234def" }))).toEqual({
      says: "Froze 3 files",
      body: "a\nb\nc",
    });
    expect(sayEntry(entry("engine.files_frozen", { step: "plan", count: 1, files: ["a"], commit: "abc1234def" })).says).toBe("Froze 1 file");
    expect(sayEntry(entry("engine.files_frozen", { step: "plan", count: 0, files: [], commit: "abc1234def" })).says).toBe("Froze again at abc1234");
    expect(sayEntry(entry("engine.frozen_touched", { step: "develop", frozen_step: "plan", count: 2, files: ["a", "b"] }))).toEqual({
      says: "Found 2 frozen files changed after the freeze, noticed after Develop",
      body: "a\nb",
      tone: "attention",
    });
    // A visit that froze again says which files, and that touched files stay touched.
    expect(sayEntry(entry("engine.files_frozen", { count: 1, reason: "Froze again 1 file: b; touched files stay touched: a" })).says).toBe(
      "Froze again 1 file: b; touched files stay touched: a",
    );
    expect(sayEntry(entry("human.frozen_accepted", { count: 1, files: ["a"], reason: "Accepted the change to 1 frozen file: a" }))).toEqual({
      says: "Accepted the change to 1 frozen file: a",
      body: "a",
    });
  });

  it("says what the planner planned", () => {
    expect(sayEntry(entry("engine.plan_recorded", { step: "plan", criteria: 4, checks: 3, expected_files: 5, added: [] }))).toEqual({
      says: "Planned: 4 criteria, 3 checks, 5 expected files",
      body: "",
    });
    expect(sayEntry(entry("engine.plan_recorded", { criteria: 1, checks: 1, expected_files: 1, added: ["More"] })).body).toBe("Added by the planner:\nMore");
  });

  it("says a document the task rests on changed in a merge", () => {
    expect(
      sayEntry(entry("engine.document_changed", { path: "docs/adr/ADR-0041.md", heading: "", named_commit: "def5678abc", merge_sha: "abc1234def", merged_task_key: "FOR-80" })).says,
    ).toBe("docs/adr/ADR-0041.md changed in FOR-80's merge (abc1234) since this task named it at def5678");
    expect(
      sayEntry(
        entry("engine.document_changed", {
          path: "docs/adr/ADR-0041.md",
          heading: "6",
          headings: ["6", "7"],
          named_commit: "def5678abc",
          named_commits: ["def5678abc", "1234567abc"],
          merge_sha: "abc1234def",
          merged_task_key: "FOR-80",
        }),
      ).says,
    ).toBe("docs/adr/ADR-0041.md, 6 and 7 changed in FOR-80's merge (abc1234) since this task named it at def5678 and 1234567");
  });

  it("says a finding an agent reported, a sighting, and the findings collected from review", () => {
    expect(sayEntry(entry("engine.finding_reported", { finding_key: "FOR-F3", severity: "S3", title: "The cache never expires" }))).toEqual({
      says: "Reported a finding: FOR-F3 (S3)",
      body: "The cache never expires",
      prose: true,
    });
    expect(sayEntry(entry("signal.resource", { name: "demo-db" }))).toBeNull();
    expect(sayEntry(entry("engine.worktree_kept", { path: "/w/FOR-1", holds: "1 commit on no branch (abc x)" }))).toEqual({
      says: "Kept the working copy at /w/FOR-1: it holds work that is on no branch",
      body: "1 commit on no branch (abc x)",
      tone: "attention",
    });
    expect(sayEntry(entry("engine.step_notes_failed", { worker: "box", error: "TypeError: x" }))).toEqual({
      says: "The notes about the worker box could not be added: the step ran without them",
      body: "TypeError: x",
      tone: "attention",
    });
    expect(sayEntry(entry("engine.resource_reported", { name: "demo-db", where: "db.example" }))).toEqual({
      says: "Reported a resource it made: demo-db. An owner confirms it.", body: "db.example", prose: true,
    }); // prettier-ignore
    expect(sayEntry(entry("engine.finding_reported", { finding_key: "FOR-F9", severity: "S2", title: "t", came_back: "FOR-F3" })).says).toBe(
      "Reported a finding: FOR-F9 (S2), FOR-F3 came back",
    );
    expect(sayEntry(entry("engine.finding_sighted", { finding_key: "FOR-F3", severity: "S3", title: "The cache never expires" })).says).toBe(
      "Reported FOR-F3 (S3) again: recorded as a sighting",
    );
    expect(
      sayEntry(entry("engine.review_findings_collected", { count: 3, reported: 3, sighted: 0, findings: ["FOR-F4", "FOR-F5", "FOR-F6"] })),
    ).toEqual({ says: "Collected 3 findings from review", body: "FOR-F4, FOR-F5, FOR-F6" });
    expect(sayEntry(entry("engine.review_findings_collected", { count: 1, reported: 0, sighted: 1, findings: ["FOR-F4"] })).says).toBe(
      "Collected 1 finding from review, 1 seen before",
    );
    expect(
      sayEntry(entry("engine.review_findings_collected", { count: 1, reported: 1, sighted: 0, findings: ["FOR-F4"], retried_by: "ada" })).says,
    ).toBe("Collected 1 finding from review, retried by ada");
    expect(
      sayEntry(entry("engine.review_findings_failed", { error: "OperationalError: disk I/O error", retry: "foreman finding collect FOR-12" })),
    ).toEqual({
      says: "Could not collect the findings from review. The merge stands. To try again: foreman finding collect FOR-12",
      body: "OperationalError: disk I/O error",
      tone: "failed",
    });
  });

  it("says whether the project's folder was brought to the merge", () => {
    expect(sayEntry(entry("engine.checkout_updated", { path: "/p/assay", branch: "main", sha: "e63280b1c2d3", from_sha: "a1" }))).toEqual({
      says: "Brought the project's folder to main at e63280b",
      mono: "/p/assay",
    });
    expect(
      sayEntry(entry("engine.checkout_behind", { path: "/p/assay", branch: "main", sha: "e63280b1", reason: "it holds staged changes that are not a commit of main" })),
    ).toEqual({
      says: "The project's folder still shows an older main",
      mono: "/p/assay",
      body: "it holds staged changes that are not a commit of main",
      tone: "failed",
    });
  });

  it("says what a route on changed paths read, from its record, not the project's groups now", () => {
    const changes = {
      head: "c52648ddceab",
      base: "a1b2c3d4e5f6",
      groups: { docs: ["docs/**"] },
      paths: ["docs/a.md", "docs/b.md"],
      paths_total: 3,
      other_paths: [],
      other_paths_total: 0,
    };
    expect(sayEntry(entry("workflow.route_taken", { reason: "Took the route to docs_test: only docs changed", changes }))).toEqual({
      says: "Took the route to docs_test: only docs changed",
      body: "Read at c52648d\nIn docs: 3 paths\ndocs/a.md\ndocs/b.md\nand 1 more\ndocs was docs/**",
    });
    expect(
      sayEntry(entry("workflow.route_taken", { reason: "No route's facts held: the default, to test", changes: { ...changes, paths: [], paths_total: 0, other_paths: ["src/a.py"], other_paths_total: 1 } })).body,
    ).toBe("Read at c52648d\nNothing in docs\nElsewhere: 1 path\nsrc/a.py\ndocs was docs/**");
    expect(sayEntry(entry("workflow.route_taken", { reason: "Took the route to plan: no criteria" })).body).toBe("");
  });

  it("says how a step went, with the colour of its outcome", () => {
    expect(sayEntry(entry("engine.test_run", { exit_code: 0, duration_seconds: 187.1, head_sha: "c52648ddceab" }))).toEqual({
      says: "Tests passed in 3 min 7 s at c52648d",
      tone: "passed",
    });
    expect(sayEntry(entry("engine.test_run", { exit_code: 2, duration_seconds: 3 })).says).toBe("Tests failed (exit code 2) in 3 s");
    // It ended well without running a check of the plan.
    const plan_checks = { outcome: "failed", checks: [{ how: "tests/test_a.py::test_x", outcome: "absent", detail: "the reports hold no test at all" }] };
    expect(sayEntry(entry("engine.test_run", { exit_code: 0, duration_seconds: 3, plan_checks }))).toMatchObject({
      tone: "failed",
      body: "1 of the plan's 1 test check did not pass.\ntests/test_a.py::test_x: not in the test report: the reports hold no test at all",
    });
    // A plan's checks before the work: failing is what they must do.
    const check = { how: "tests/test_a.py::test_x", outcome: "failed", detail: "", failure: "assert 0" };
    expect(sayEntry(entry("engine.plan_checks_run", { command: "pytest a", exit_code: 1, checks_before: { outcome: "shown", checks: [check] } }))).toEqual({
      says: "The plan's 1 test check failed before the work started, as a check must.",
      mono: "pytest a",
      body: "tests/test_a.py::test_x: failed\nassert 0",
      tone: "passed",
    });
    const passed = { outcome: "sent_back", checks: [{ ...check, outcome: "passed", failure: undefined }] };
    expect(sayEntry(entry("engine.plan_checks_run", { checks_before: passed }))).toMatchObject({
      body: "tests/test_a.py::test_x: passed already",
      tone: "failed",
    });
    expect(sayEntry(entry("workflow.paused", { reason: "human_gate", policy: "merge_approval" })).says).toBe(
      "Waiting for a user: merge approval",
    );
    expect(sayEntry(entry("workflow.resumed", { decision: "approve", next_step: "merge" })).says).toBe("A user approved");
    expect(sayEntry(entry("workflow.gate_auto_approved", { policy: "merge_approval", step: "merge_approval" })).says).toBe(
      "Approved without asking anyone",
    );
    expect(sayEntry(entry("engine.test_started", { command: "npm test" }))).toEqual({ says: "Ran", mono: "npm test" });
  });

  it("says why the engine asked again", () => {
    expect(sayEntry(entry("engine.output_contract_retry", { reason: "approved_unread" })).says).toMatch(/without opening a file/);
    expect(sayEntry(entry("engine.output_contract_retry", { reason: "missing_completion_marker" })).says).toMatch(/completion marker/);
  });

  it("shows the reason a refused review was given when it was asked to review again", () => {
    const said = sayEntry(entry("engine.output_contract_retry", { reason: "verdict_agreement", refusal: "criterion 1 cites `make x`" }));
    expect(said.says).toMatch(/review again/);
    expect(said.body).toBe("criterion 1 cites `make x`");
  });

  it("shows the sizes a plan over the limit was given when it was asked for again", () => {
    const refusal = "the plan is too long: it has 120000 characters, and at most 100000 are allowed";
    const said = sayEntry(entry("engine.output_contract_retry", { reason: "plan_too_long", refusal }));
    expect(said.says).toMatch(/Asked for it again, shorter/);
    expect(said.body).toBe(refusal);
  });

  it("shows what was wrong with a record when it was asked for again", () => {
    const refusal = "The step's record is not usable: the record has undeclared field(s) extra";
    const said = sayEntry(entry("engine.output_contract_retry", { reason: "record_format", refusal }));
    expect(said.says).toBe("The step's record could not be used. Asked for it again.");
    expect(said.body).toBe(refusal);
  });

  it("shows what was wrong with a question when it was asked for again", () => {
    const refusal = "The step's question is not usable: `options` needs at least 2 options, got 1";
    const said = sayEntry(entry("engine.output_contract_retry", { reason: "question_format", refusal }));
    expect(said.says).toBe("The question was not in the required form. Asked again.");
    expect(said.body).toBe(refusal);
  });

  it("leaves to the step's facts what they say: its model, its tools, how it started and ended, what came next", () => {
    for (const kind of [
      "workflow.step_started",
      "workflow.model_selected",
      "engine.role_policy",
      "agent.started",
      "agent.completed",
      "engine.review_recorded",
      "workflow.step_completed",
      "workflow.transition",
    ]) {
      expect(sayEntry(entry(kind, { step: "review", outcome: "approve" }))).toBeNull();
    }
  });

  it("says nothing of a usage limit that lets the account go on, and says one that stopped it", () => {
    expect(sayEntry(entry("agent.rate_limit", { rate_limit_type: "seven_day", status: "allowed_warning" }))).toBeNull();
    expect(sayEntry(entry("agent.rate_limit", { rate_limit_type: "seven_day", status: "rejected" }))).toEqual({
      says: "Stopped by the account's usage limit (seven day)",
      tone: "failed",
    });
  });

  it("shows an agent's words without the decision it opens with or the marker it ends with", () => {
    expect(ownWords("APPROVE\n\nI read the whole diff.")).toBe("I read the whole diff.");
    expect(ownWords("STEER: The log can still contain the host.\n\nMore.")).toBe("The log can still contain the host.\n\nMore.");
    expect(ownWords("Decision: DENY - out of scope")).toBe("out of scope");
    expect(ownWords("Done, and committed.\n\nTASK_COMPLETE\n")).toBe("Done, and committed.");
    // A word that only begins like a decision is the agent's own.
    expect(ownWords("APPROVED changes are listed below.")).toBe("APPROVED changes are listed below.");
    expect(sayEntry(entry("agent.message", { text: "APPROVE" }))).toBeNull();
  });

  it("says what a user did by hand, and why", () => {
    expect(
      sayEntry(entry("human.task_completed", { by: "Claude", reason: "Merged by hand.", from_status: "in_progress" })),
    ).toEqual({ says: "Marked done by hand by Claude", body: "Merged by hand.", prose: true });
    expect(sayEntry(entry("human.task_cancelled", {})).says).toBe("Cancelled");
  });

  it("shows what a tool returned without a line of its own, unless it failed", () => {
    expect(sayEntry(entry("agent.tool_result", { is_error: false, length: 12, preview: "\n\n  first\nsecond\n" }))).toEqual({
      says: "",
      body: "  first\nsecond",
      tone: null,
    });
    expect(sayEntry(entry("agent.tool_result", { is_error: true, preview: "boom" }))).toMatchObject({ says: "It failed", tone: "failed" });
    // A tool the role was not given: what happened, not an error.
    expect(
      sayEntry(entry("agent.tool_result", { is_error: true, preview: "<tool_use_error>Error: No such tool available: Bash. Bash is disabled.</tool_use_error>" })),
    ).toEqual({ says: "Not run: this role may not use Bash" });
    expect(sayEntry(entry("agent.tool_result", { is_error: false, preview: "" }))).toBeNull();
  });

  it("leaves out the engine's bookkeeping and what it has no words for; the transcript keeps them", () => {
    expect(sayEntry(entry("engine.context_write", { path: ".foreman/context.md" }))).toBeNull();
    expect(sayEntry(entry("agent.cost_update", { cumulative_usd: 1 }))).toBeNull();
    expect(sayEntry(entry("engine.sprint_ready", { sprint_id: "s", task_ids: ["a"] }))).toBeNull();
  });

  it("shortens a path inside a working copy and leaves others alone", () => {
    expect(shortPath("/a/.foreman/worktrees/FOR-1/src/x.py")).toBe("src/x.py");
    expect(shortPath("docs/x.md")).toBe("docs/x.md");
  });
});

describe("a run's story", () => {
  it("gathers test output into one block and drops a closing message that repeats", () => {
    const lines = narrate([
      entry("engine.test_started", { command: "npm test" }),
      { at, kind: "engine.test_output", stream: "stdout", text: "line one" },
      { at, kind: "engine.test_output", stream: "stdout", text: "line two" },
      entry("engine.test_run", { exit_code: 0, duration_seconds: 1 }),
      entry("agent.message", { phase: "assistant", text: "APPROVE\n\nThe change is right." }),
      entry("agent.message", { phase: "result", text: "APPROVE\n\nThe change is right." }),
      entry("engine.context_write", { path: "x" }),
    ]);
    expect(lines.map((line) => line.kind)).toEqual(["engine.test_started", "engine.test_output", "engine.test_run", "agent.message"]);
    expect(lines[1]).toMatchObject({ output: true, body: "line one\nline two" });
    expect(lines[3]).toMatchObject({ body: "The change is right.", prose: true });
  });

  it("says a refused signal, and makes every refused signal of a run one line with a count", () => {
    expect(sayEntry(entry("signal.invalid", { signal: "finding", reason: "finding missing required 'title'" }))).toMatchObject({
      says: "A signal was refused",
      body: "finding: finding missing required 'title'",
    });
    expect(sayEntry(entry("signal.unknown", { type: "nudge", reason: "unknown signal type" })).body).toBe("nudge: unknown signal type");
    expect(sayEntry(entry("signal.invalid", { raw: "{", reason: "invalid JSON" })).body).toBe("invalid JSON");
    const refused = Array.from({ length: 7 }, (_, index) => entry("signal.invalid", { reason: `reason ${index + 1}` }));
    const lines = narrate([
      entry("signal.progress", { message: "Half done" }),
      refused[0],
      entry("signal.rejected", { signal: "task_created", reason: "Role 'x' may not emit task_created." }),
      ...refused.slice(1),
    ]);
    expect(lines.map((line) => line.kind)).toEqual(["signal.progress", "signal.invalid"]);
    expect(lines[1].says).toBe("8 signals were refused");
    expect(lines[1].body).toBe(
      ["reason 1", "task_created: Role 'x' may not emit task_created.", "reason 2", "reason 3", "reason 4", "and 3 more"].join("\n"),
    );
    expect(narrate([refused[0]])[0]).toMatchObject({ says: "A signal was refused", body: "reason 1" });
  });

  it("says that code names a new ADR's file, and what to write instead", () => {
    const said = sayEntry(
      entry("engine.adr_references", {
        references: [{ path: "app.py", line: 3, text: "docs/adr/new-cache.md", instead: "ADR cache" }],
        detail: "- app.py:3: `docs/adr/new-cache.md` becomes `ADR cache`",
      }),
    );
    expect(said.says).toBe("Code names a new ADR by the file name it loses at the merge (1 place)");
    expect(said).toMatchObject({ body: "- app.py:3: `docs/adr/new-cache.md` becomes `ADR cache`", tone: "failed" });
  });

  it("describes merge retest events without calling them a blocked merge", () => {
    const movedAfterApproval = sayEntry(
      entry("engine.merge_retest", {
        reason: "moved_after_approval",
        approved_sha: "abcdef1234567",
        head_sha: "9876543210abc",
        retest_step: "test",
      }),
    );
    expect(movedAfterApproval.says).toContain("returning to Test");
    expect(movedAfterApproval.says.toLowerCase()).not.toContain("blocked");
    expect(movedAfterApproval.tone).toBeUndefined();

    const movedDuringMerge = sayEntry(
      entry("engine.merge_retest", {
        reason: "branch_moved_during_merge",
        landed_sha: "abcdef1234567",
        head_sha: "9876543210abc",
      }),
    );
    expect(movedDuringMerge.says).toContain("returning to test");
    expect(movedDuringMerge.says.toLowerCase()).not.toContain("blocked");
    expect(movedDuringMerge.tone).toBeUndefined();
  });

  it("says a merge a person made by hand, and who, beside Foreman's own", () => {
    const merge = { branch: "fix/x", target: "main", sha: "b8c00978e2f8" };
    expect(sayEntry(entry("engine.merge", merge))).toEqual({ says: "Merged into main at b8c0097", mono: "fix/x", tone: "passed" });
    expect(sayEntry(entry("human.merge_corrected", { sha: "3f9c2a1000", earlier: { sha: merge.sha }, by: "masis", reason: "Wrong commit." }))).toEqual({
      says: "Corrected the recorded merge from b8c0097 to 3f9c2a1 by masis",
      body: "Wrong commit.",
      prose: true,
    });
    expect(sayEntry(entry("engine.merge", { ...merge, by: "masis", by_hand: true, reason: "Reviewed by hand." }))).toEqual({
      says: "Merged by hand into main at b8c0097 by masis",
      mono: "fix/x",
      tone: "passed",
    });
  });

  it("is empty for a run that recorded nothing", () => {
    expect(narrate([])).toEqual([]);
    expect(narrate(undefined)).toEqual([]);
  });
});
