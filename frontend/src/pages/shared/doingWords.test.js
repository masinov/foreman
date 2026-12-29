import { readFileSync } from "node:fs";
import { join } from "node:path";

import { doingWords, runningWords, sinceOf, stepDoing, waitWords } from "./doingWords";

const now = new Date(2026, 11, 28, 15, 0);
const at = (hour, minute) => new Date(2026, 11, 28, hour, minute).toISOString();
const engine = (state, key = null) => ({ state, task_id: key ? `t-${key}` : null, task_key: key });
const todo = (fields) => ({ id: "t", task_key: "FOR-9", status: "todo", ...fields });
const underWay = (fields) => ({ id: "t", task_key: "FOR-9", status: "in_progress", workflow_current_step: "test", ...fields });
const blocked = (fields) => ({ ...underWay(fields), status: "blocked" });
const start = (reason, waits_for) => todo({ start_wait: { reason, waits_for, words: "" } });
const resource = (item) => ({ asked_at: at(14, 6), waits_for: [{ place: "server", held_by: [], cap: null, test_run: false, ...item }] });
const running = (fields) => ({ started_at: at(14, 50), worker: "bench", worker_seen_at: at(15, 0), queued: null, last: null, ...fields });
const hold = (fields) => ({ scope: "task", kind: "pause", mode: "finish_step", by: "ana", at: at(14, 2), ...fields });

// Every wait the engine records, and what the page says of it.
const WAITS = [
  // What keeps a task from starting (domain/start_waits.py).
  ["the tasks it depends on", todo({ waits_for: ["FOR-1", "FOR-2"] }), "after FOR-1 and FOR-2"],
  ["depends_on", start("depends_on", ["FOR-1"]), "after FOR-1"],
  ["many tasks", start("depends_on", ["FOR-1", "FOR-2", "FOR-3", "FOR-4", "FOR-5"]), "after FOR-1 and 4 others"],
  ["places_taken", start("places_taken", ["FOR-1", "FOR-2"]), "after FOR-1 or FOR-2"],
  ["places_taken, by many", start("places_taken", ["FOR-1", "FOR-2", "FOR-3", "FOR-4"]), "after one of 4 tasks"],
  ["places_taken, by none named", start("places_taken", []), "for a free place"],
  ["overlaps", start("overlaps", ["FOR-1"]), "after FOR-1, same files"],
  ["alone", start("alone", ["FOR-1", "FOR-2"]), "after FOR-1 and FOR-2, not beside them"],
  ["queue_held", start("queue_held", ["FOR-1"]), "after FOR-1, which holds the queue"],
  ["new_code", start("new_code", ["FOR-1"]), "after FOR-1 and a restart"],
  ["new_code, nothing left to end", start("new_code", []), "for a restart onto new code"],
  ["a reason with no words here yet", todo({ start_wait: { reason: "later", waits_for: ["FOR-1"], words: "the engine's own words" } }), "the engine's own words"],
  // What a step under way waits for.
  ["a lock a task has", underWay({ waits_for_resources: resource({ name: "staging", held_by: ["FOR-1"] }) }), "after FOR-1, which has staging"],
  ["a lock two tasks have", underWay({ waits_for_resources: resource({ name: "bench", held_by: ["FOR-1", "FOR-2"] }) }), "after FOR-1 or FOR-2, which have bench"],
  ["a lock another project has", underWay({ waits_for_resources: resource({ name: "staging", held_by: ["a task of another project"] }) }), "after a task of another project, which has staging"],
  ["a lock nobody has", underWay({ waits_for_resources: resource({ name: "staging" }) }), "for its turn for staging"],
  ["the full test run", underWay({ waits_for_resources: resource({ name: "test-database", held_by: ["FOR-1"], test_run: true }) }), "after FOR-1's test run (test-database)"],
  ["a merge", underWay({ waits_for_resources: resource({ name: "merge", place: "project", held_by: ["FOR-1"] }) }), "after FOR-1's merge"],
  [
    "a limit of one backend's steps",
    underWay({ waits_for_resources: resource({ name: "steps.claude_code", held_by: ["FOR-1"], cap: "Claude Code runs 1 step at once here" }) }),
    "after FOR-1's Claude Code step",
  ],
  ["a usage limit", underWay({ waits_for_backend: { backend: "claude_code", until: at(16, 30) } }), "for Claude Code usage, until 16:30"],
  ["a usage limit of every backend", todo({ waits_for_backend: { backend: "every backend", until: at(16, 30) } }), "for usage of every backend, until 16:30"],
  ["the worker it is pinned to", underWay({ running: running({ queued: { worker: "bench-win", since: at(14, 55) } }) }), "for bench-win to take it"],
  ["any worker", underWay({ running: running({ queued: { worker: null, since: at(14, 55) } }) }), "for a worker to take it"],
  ["a silent worker", underWay({ running: running({ worker_seen_at: at(14, 40) }) }), "bench has not answered since 14:40"],
  ["its turn, after the task that runs", underWay({}), "after FOR-1", engine("running", "FOR-1")],
  ["its turn, asked to run next", underWay({ run_next: true }), "runs next"],
  ["a worker to run the project", underWay({}), "no worker runs this project", engine("stopped")],
  // What a person has to do, or did.
  ["the merge approval", blocked({ awaiting_human_gate: true, gate_policy: "merge_approval" }), "waits for merge approval"],
  ["the plan approval", blocked({ awaiting_human_gate: true, gate_policy: "plan_approval" }), "waits for plan approval"],
  ["another approval", blocked({ awaiting_human_gate: true, gate_policy: "release" }), "waits for approval"],
  ["an answer", blocked({ blocked_kind: "question" }), "asked a question"],
  ["a block", blocked({ blocked_reason: "**Tests** failed twice.\nMore." }), "blocked: Tests failed twice."],
  ["to be accepted", { id: "t", status: "triage" }, "waits to be accepted"],
  ["a pause", todo({ hold: hold() }), "paused by ana at 14:02"],
  ["a stop", underWay({ hold: hold({ mode: "now" }) }), "stopped by ana at 14:02"],
  ["a block of its sprint", todo({ hold: hold({ kind: "block", scope: "sprint", reason: "design review" }) }), "the sprint is blocked: design review"],
  ["a block once its step ends", underWay({ hold: hold({ kind: "blocking", reason: "wrong plan" }) }), "blocked when its step ends: wrong plan"],
];

describe("what a task waits for", () => {
  it.each(WAITS)("is said in one line: %s", (_, task, words, worker = null) => {
    expect(waitWords(task, worker, now)).toBe(words);
    expect(words).not.toContain("\n");
  });

  it("has words of its own for every reason the engine records a task was passed over for", () => {
    const source = readFileSync(join(process.cwd(), "..", "foreman", "domain", "start_waits.py"), "utf8");
    const reasons = [...source.match(/START_WAIT_REASONS[^(]*\(([^)]*)\)/)[1].matchAll(/"(\w+)"/g)].map((match) => match[1]);
    expect(reasons).toContain("overlaps");
    for (const reason of reasons) {
      expect(waitWords(start(reason, ["FOR-1"]), null, now), reason).toMatch(/^after FOR-1/);
    }
  });

  it("is nothing for a task that runs, is done, or may start", () => {
    expect(waitWords(underWay({ running: running() }), null, now)).toBe("");
    expect(waitWords({ id: "t", status: "done" }, null, now)).toBe("");
    expect(waitWords(todo({}), engine("running"), now)).toBe("");
    // The engine is on the task itself.
    expect(waitWords(underWay({}), engine("running", "FOR-9"), now)).toBe("");
  });
});

describe("what a task under way does", () => {
  it("is its step, then what it waits for or did last", () => {
    expect(doingWords(underWay({ waits_for_resources: resource({ name: "staging", held_by: ["FOR-1"] }) }), null, now)).toBe("Test, after FOR-1, which has staging");
    const develop = (fields) => underWay({ workflow_current_step: "develop", running: running(fields) });
    expect(doingWords(develop({ last: { path: "src/tickets/layout.ts" } }), null, now)).toBe("Develop, editing src/tickets/layout.ts");
    expect(doingWords(develop({ last: { text: "\n**Reading** the `spec`\nthen" } }), null, now)).toBe("Develop, Reading the spec");
    expect(doingWords(develop({}), null, now)).toBe("Develop");
  });

  it("names its step once where the wait does", () => {
    expect(doingWords(blocked({ workflow_current_step: "merge_approval", awaiting_human_gate: true, gate_policy: "merge_approval" }), null, now)).toBe("Waits for merge approval");
  });

  it("says what a command of its agent waits for while the step runs", () => {
    const task = underWay({ running: running(), command_waits_for_resources: resource({ name: "bench", held_by: ["FOR-1"] }) });
    expect(doingWords(task, null, now)).toBe("Test, a command waits after FOR-1, which has bench");
  });

  it("counts from when its step began, was sent, or began to wait", () => {
    expect(sinceOf(underWay({ running: running() }))).toBe(at(14, 50));
    expect(sinceOf(underWay({ running: running({ queued: { worker: null, since: at(14, 55) } }) }))).toBe(at(14, 55));
    expect(sinceOf(underWay({ waits_for_resources: resource({ name: "x" }) }))).toBe(at(14, 6));
    expect(sinceOf(blocked({ waits_since: at(13, 0) }))).toBe(at(13, 0));
  });
});

describe("a task that runs", () => {
  const agent = (fields) => running({ role: "developer", ...fields });

  it("says its key, its step, for how long and where", () => {
    expect(runningWords(underWay({ running: agent() }), now)).toBe("FOR-9, in Test for 10 min on bench");
    expect(runningWords(underWay({ running: agent({ worker: null, started_at: at(12, 58) }) }), now)).toBe("FOR-9, in Test for 2 h 2 min on This server");
    expect(runningWords(underWay({ running: agent({ started_at: at(14, 59) }) }), now)).toMatch(/^FOR-9, in Test for (1 min|less than a minute) on bench$/);
    expect(runningWords(underWay({ running: agent({ started_at: new Date(2026, 10, 11, 9).toISOString() }) }), now)).toBe("FOR-9, in Test since 11 Nov on bench");
  });

  it("says what it waits for where it does not go on", () => {
    expect(runningWords(underWay({ running: agent({ queued: { worker: "bench", since: at(14, 55) } }) }), now)).toBe("FOR-9, in Test for 5 min, waits for bench to take it");
    expect(runningWords(underWay({ running: agent({ worker_seen_at: at(14, 40) }) }), now)).toBe("FOR-9, in Test for 10 min on bench, bench has not answered since 14:40");
    const task = underWay({ running: agent(), command_waits_for_resources: resource({ name: "bench", held_by: ["FOR-1"] }) });
    expect(runningWords(task, now)).toBe("FOR-9, in Test for 10 min on bench, a command waits after FOR-1, which has bench");
  });

  it("says what its step does while its agent has said nothing", () => {
    const doing = (fields) => stepDoing(underWay({ running: running(fields) }));
    expect(doing({ role: "developer", last: { path: "src/a.py" } })).toBe("Editing src/a.py.");
    expect(doing({ role: "code_reviewer" })).toBe("The code reviewer has not said anything yet.");
    expect(doing({ role: "_builtin:run_tests" })).toBe("Running the project's tests.");
    expect(doing({ role: "_builtin:merge" })).toBe("Merging the task's branch.");
    expect(doing({ role: "_builtin:command" })).toBe("Running the step's command.");
    expect(doing({ role: "developer", queued: { worker: null, since: at(14, 55) } })).toBe("");
    expect(stepDoing(underWay({}))).toBe("");
  });
});
