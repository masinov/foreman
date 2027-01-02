import { workspaceWorkWords, workWords } from "./workWords";

const now = new Date(2026, 11, 28, 15, 0);
const at = new Date(2026, 11, 28, 14, 2).toISOString();
const said = (work) => {
  const { text, line, detail } = workWords(work, now);
  return [text, line, detail];
};

describe("the state of a sprint's work", () => {
  // The word of the top bar, the line of a list, and what a hover or a tap adds to the word.
  it.each([
    ["no active sprint", null, "Not started", "Not started", ""],
    ["a step that runs", { state: "working", task_key: "FOR-1", step: "code_review" }, "Working", "Working on FOR-1 Code review", "FOR-1 Code review"],
    ["one beside paused tasks", { state: "working", task_key: "FOR-1", step: "test", paused: 2 }, "Working", "Working on FOR-1 Test, 2 paused", "FOR-1 Test, 2 paused"],
    ["a pause that waits for the step", { state: "pausing", task_key: "FOR-1", step: "develop" }, "Pausing", "Pausing, Develop finishing", "FOR-1 Develop finishes first"],
    ["a stop under way", { state: "stopping", task_key: "FOR-1", step: "develop" }, "Stopping", "Stopping Develop", "FOR-1 Develop"],
    ["a pause", { state: "paused", by: "ana", at }, "Paused", "Paused since 14:02", "Paused by ana since 14:02"],
    ["a stop", { state: "stopped", by: "ana", at }, "Stopped", "Stopped since 14:02", "Stopped by ana since 14:02; the cut step runs again on Resume"],
    ["some tasks paused", { state: "some_paused", paused: 2 }, "2 paused", "2 paused", ""],
    ["a block", { state: "blocked", scope: "sprint", by: "ana", at, reason: "design review" }, "Blocked", "Blocked since 14:02", "Blocked by ana since 14:02: design review"],
    ["the workspace's block", { state: "blocked", scope: "workspace", by: "ana", at, reason: "freeze" }, "Workspace blocked", "Workspace blocked", "Blocked by ana since 14:02: freeze"],
    ["every task done", { state: "ready_to_finish" }, "Ready to finish", "Ready to finish", "Every task is done or cancelled."],
    [
      "a role that cannot be used",
      { state: "unusable_definitions", unusable: { message: "Nothing runs until role 'x' can be used.", definitions: [{ kind: "role", id: "x" }] } },
      "Held",
      "Held: a role cannot be used",
      "Nothing runs until role 'x' can be used.",
    ],
    [
      "the day's limit",
      { state: "day_limit", day_limit: { message: "The project spent $21.00 today, and its limit is $20.00 a day." } },
      "Held",
      "Held: today's spending limit is reached",
      "The project spent $21.00 today, and its limit is $20.00 a day.",
    ],
    ["a wait", { state: "waiting" }, "Waiting", "Waiting", ""],
    ["no worker", { state: "waiting", no_worker: true }, "No worker", "Waiting, no worker", "Waiting. No worker runs this project."],
    [
      "no worker over a pause",
      { state: "paused", by: "ana", at, no_worker: true },
      "No worker",
      "Paused since 14:02, no worker",
      "Paused. Paused by ana since 14:02. No worker runs this project.",
    ],
  ])("is a word, a line and a detail for %s", (_name, work, text, line, detail) => {
    expect(said(work)).toEqual([text, line, detail]);
    // No task is named in the top bar.
    expect(text).not.toMatch(/FOR-/);
  });
});

it("is blue only while something runs, and red for a block", () => {
  const tone = (work) => workWords(work, now).tone;
  expect(tone({ state: "working", task_key: "FOR-1", step: "test" })).toBe("running");
  expect(tone({ state: "working", task_key: "FOR-1", step: "test", no_worker: true })).toBe("attention");
  expect(tone({ state: "blocked", scope: "sprint", by: "ana", at, reason: "freeze" })).toBe("failed");
  expect(tone({ state: "paused", by: "ana", at })).toBe("idle");
});

describe("the state of every project's work together", () => {
  const working = (running) => ({ work: { state: "working", step_running: true, running } });
  const words = (projects, block = null) => {
    const { text, detail } = workspaceWorkWords(projects, block, now);
    return [text, detail];
  };

  it("is a word, with how much runs in its detail", () => {
    expect(words([working(2), working(1)])).toEqual(["Working", "3 tasks in 2 projects"]);
    expect(words([working(1), { work: { state: "paused", paused: 2 } }])).toEqual(["Working", "1 task in 1 project, 2 paused"]);
    expect(words([{ work: { state: "paused", paused: 2 } }])).toEqual(["2 paused", ""]);
    expect(words([{ work: { state: "waiting" } }])).toEqual(["Waiting", ""]);
    expect(words([{ work: { state: "not_started" } }])).toEqual(["Nothing running", ""]);
    expect(words([working(1)], { by: "ana", at, reason: "freeze" })).toEqual(["Blocked", "Blocked by ana since 14:02: freeze"]);
  });
});
