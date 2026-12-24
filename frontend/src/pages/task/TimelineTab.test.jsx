import { fireEvent, screen, waitFor, within } from "@testing-library/react";

import { createFakeFetch, renderApp, reply } from "../../testing/fakeApi";
import { TASK_ID, taskDetail, TASK_URL, taskRoutes } from "../../testing/taskFixture";
import { fact, manyVisits, move, named, SECOND, storyEntries, TIMELINE_URL, timelinePayload, visit, visitRun } from "../../testing/timelineFixture";
import { ROWS_SHOWN } from "./TimelineTab";

const PATH = `/dashboard/tasks/${TASK_ID}/timeline`;
const noteUrl = (id) => `GET /api/v1/projects/foreman/notes/${id}`;
const NOTES = {
  [noteUrl("note-12")]: { id: "note-12", note_key: "FOR-N12", text: "Close the worktree.", state: "kept", state_words: "kept", kept_at: "2026-11-01T00:00:00Z", written_by: { kind: "run" } },
  // Kept only after the step had it: then it was a reported one.
  [noteUrl("note-17")]: { id: "note-17", note_key: "FOR-N17", text: "Run it as the worker's user.", state: "kept", state_words: "kept", kept_at: "2026-11-20T00:00:00Z", written_by: { kind: "run" } },
};

async function renderTimeline(payload, extra = {}) {
  const fetchImpl = createFakeFetch({ ...taskRoutes(), [TIMELINE_URL]: payload, ...extra });
  const utils = renderApp(PATH, fetchImpl);
  const list = await screen.findByRole("list", { name: "Timeline" });
  const rows = () => [...list.children];
  const row = (name) => screen.getByRole("heading", { level: 3, name }).closest("li");
  return { ...utils, fetchImpl, list, rows, row };
}

const reads = (fetchImpl) => fetchImpl.calls.filter((call) => `${call.method} ${call.url}` === TIMELINE_URL).length;

describe("a task's timeline", () => {
  it("lists the visits in order, a step passed over as a row of its own with no number", async () => {
    const { rows } = await renderTimeline(timelinePayload(storyEntries()));
    expect(rows().map((item) => within(item).getByRole("heading", { level: 3 }).textContent)).toEqual([
      "1 · Develop",
      "2 · Test",
      "3 · Develop",
      "4 · Test",
      "Security review",
      "5 · Review",
      "6 · Merge approval",
      "7 · Merge",
    ]);
    expect(screen.getByRole("link", { name: "Timeline" })).toHaveAttribute("aria-current", "page");
  });

  it("says who ran a visit, when and at what cost, the move out and who made it", async () => {
    const { row } = await renderTimeline(timelinePayload(storyEntries()));
    const develop = row("1 · Develop");
    expect(develop).toHaveTextContent("Developer · Claude Code");
    expect(develop).toHaveTextContent(/11 Nov, \d\d:02–\d\d:31 · \$0\.84/);
    expect(develop).toHaveTextContent("Moved to: Test by the step: its outcome done");
    expect(within(develop).getByRole("link", { name: "In Activity (1 · Develop)" })).toHaveAttribute("href", `/dashboard/tasks/${TASK_ID}/activity?run=run-1`);
    expect(row("2 · Test")).toHaveTextContent("the project's tests · on worker-a");
    expect(row("3 · Develop")).toHaveTextContent("visit 2");
    expect(row("6 · Merge approval")).toHaveTextContent("Moved to: Merge by a policy: merge_approval=auto, for commit 77b2d10");
    expect(row("7 · Merge")).toHaveTextContent("Moved to: The end");
  });

  it("puts what the engine established beside what was said, each with its level in words", async () => {
    const { row } = await renderTimeline(timelinePayload(storyEntries()));
    const develop = row("1 · Develop");
    expect(within(develop).getByRole("region", { name: "The engine established" })).toHaveTextContent("Engine saw commit a41c0e2, 2 files +40 −7");
    const said = within(develop).getByRole("region", { name: "An agent or a person said" });
    expect(said).toHaveTextContent("Agent said “The reclaim skips a leased tree.”criteria 1 and 2 verified; criterion 3 not verified");
    const test = row("2 · Test");
    expect(test).toHaveTextContent("Engine ran pytest -q at a41c0e2 · exit 1 · 2 of 1,412 tests failed");
    expect(test).toHaveTextContent("Nothing: this step has no agent.");
    expect(test).not.toHaveTextContent("What it was given");
    const review = row("5 · Review");
    expect(review).toHaveTextContent("ran pytest a: passed (the engine saw exit 0)");
    expect(review).toHaveTextContent("ran npm test: passed (the engine did not see it run)");
  });

  it("cuts a long command after its second line, with Show all, and leaves how it ended in view", async () => {
    // jsdom measures nothing: a text of more than 100 characters is taller than its box.
    const heights = vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockImplementation(function height() {
      return this.textContent.length > 100 ? 200 : 0;
    });
    const long = `npm test && ${"./venv/bin/python -m pytest tests -n auto -q && ".repeat(6)}true`;
    const entries = [
      visit("test", 1, {
        runs: [visitRun("t", "_builtin:run_tests")],
        engine: [fact("tests.result", "engine_ran", { command: long, exit_code: 1, timed_out: false })],
      }),
      visit("test", 2, {
        runs: [visitRun("t2", "_builtin:run_tests")],
        engine: [fact("tests.result", "engine_ran", { command: "pytest -q", exit_code: 0, timed_out: false })],
      }),
    ];
    const { row } = await renderTimeline(timelinePayload(entries));
    const text = within(row("1 · Test")).getByText(long).closest(".long-text__text");
    expect(text).toHaveClass("long-text__text--folded");
    expect(text.style.getPropertyValue("--long-text-lines")).toBe("2");
    expect(text).not.toHaveTextContent("exit 1");
    expect(row("1 · Test")).toHaveTextContent("exit 1");
    fireEvent.click(within(row("1 · Test")).getByRole("button", { name: "Show all" }));
    expect(text).not.toHaveClass("long-text__text--folded");
    expect(within(row("2 · Test")).queryByRole("button", { name: "Show all" })).toBeNull();
    heights.mockRestore();
  });

  it("shows a command seen again in a visit with the same exit once, with how many times", async () => {
    const seen = (command, exit_code) => fact("review.command", "engine_saw", { command, cited_as: "tests", exit_code });
    const ran = (output_tail) => fact("tests.result", "engine_ran", { command: "make test", exit_code: 1, timed_out: false, output_tail });
    const said = { command: "pytest a", said: "passed", engine_saw: { exit_code: 0 }, check: "confirmed" };
    const entries = [
      visit("review", 1, {
        runs: [visitRun("r", "code_reviewer")],
        engine: [seen("pytest a", 0), seen("pytest b", 0), seen("pytest a", 1), seen("pytest a", 0), seen("pytest a", 0)],
        said: [fact("review.tests", "agent_said", [], { checks: [said, said] })],
      }),
      visit("review", 2, { runs: [visitRun("r2", "code_reviewer")], engine: [seen("pytest a", 0)] }),
      visit("test", 1, { runs: [visitRun("t", "_builtin:run_tests")], engine: [ran("first end"), ran("second end")] }),
    ];
    const { row } = await renderTimeline(timelinePayload(entries));
    const lines = (name) => within(within(row(name)).getByRole("region", { name: "The engine established" })).getAllByRole("listitem");
    expect(lines("1 · Review").map((line) => line.textContent)).toEqual([
      "Engine saw ran pytest a: exit 0 · 3 times",
      "Engine saw ran pytest b: exit 0",
      "Engine saw ran pytest a: exit 1",
    ]);
    expect(row("1 · Review")).toHaveTextContent("ran pytest a: passed (the engine saw exit 0) · 2 times");
    // Another visit counts its own.
    expect(lines("2 · Review").map((line) => line.textContent)).toEqual(["Engine saw ran pytest a: exit 0"]);
    // Each output is kept.
    expect(lines("3 · Test")).toHaveLength(1);
    expect(row("3 · Test")).toHaveTextContent("exit 1 · 2 times");
    for (const [name, output] of [["1 of 2", "first end"], ["2 of 2", "second end"]]) {
      fireEvent.click(within(row("3 · Test")).getByRole("button", { name: `The end of its output, ${name}` }));
      expect(row("3 · Test")).toHaveTextContent(output);
    }
  });

  it("shows a person's override with the person, the reason, where the outcome led and the checks passed over", async () => {
    const { row } = await renderTimeline(timelinePayload(storyEntries()));
    const review = row("5 · Review");
    expect(review).toHaveTextContent(/Moved to: Merge approval by an override \(move\): mia, 11 Nov, /);
    expect(review).toHaveTextContent("“The rename asked for is cosmetic.”");
    expect(review).toHaveTextContent("The outcome deny would have led to Develop. Passed over: code review approved, at 77b2d10.");
    const merge = within(row("7 · Merge")).getByRole("region", { name: "What the merge requires, and how each was met" });
    const lines = within(merge).getAllByRole("listitem").map((item) => item.textContent);
    expect(lines).toContain("Met · tests passed · at 77b2d10, Engine ran");
    expect(lines).toContain("Met · merge approved · by the policy merge_approval=auto");
    expect(lines).toContain("Passed over · code review approved · by the override of mia");
  });

  it("shows what a condition read when it passed a step over", async () => {
    const { row } = await renderTimeline(timelinePayload(storyEntries()));
    const over = row("Security review");
    expect(over).toHaveTextContent("passed over · not run");
    expect(over).toHaveTextContent("Its route holds when the task changed files in security.");
    const read = Object.fromEntries([...over.querySelectorAll("dl > div")].map((item) => [item.children[0].textContent, item.children[1].textContent]));
    expect(read).toEqual({
      Commit: "77b2d10",
      "Changed paths": "src/worktrees.py",
      "Group security": "src/auth/**",
      Matched: "none",
      "Went to": "Review, on the default route",
    });
  });

  it("names the default's step when a condition chose another route", async () => {
    const why = [{ condition: "label:docs", value: true }];
    const out = move("develop", "test", "done", {
      conditions: { default_taken: false, held: why, not_held: [], default_step: "review", passed_over_step: { step: "review", why }, not_taken: [] },
    });
    const { row } = await renderTimeline(timelinePayload([visit("develop", 1, { runs: [visitRun("r", "developer")], move_out: out })]));
    expect(row("Review")).toHaveTextContent("The default route goes here. It was passed over because the task is labelled docs.");
    expect(row("Review")).toHaveTextContent("label:docs");
  });

  it("folds what a step was given, and reads its notes only when it is opened", async () => {
    const { row, fetchImpl } = await renderTimeline(timelinePayload(storyEntries()), NOTES);
    // A part of size 0 was given nothing.
    expect(within(row("1 · Develop")).getByRole("button", { name: /^What it was given · 2 parts to/ })).toHaveAttribute("aria-expanded", "false");
    const develop = row("3 · Develop");
    const noteReads = () => fetchImpl.calls.filter((call) => call.url.includes("/notes/")).length;
    expect(noteReads()).toBe(0);
    const button = within(develop).getByRole("button", { name: "What it was given · 2 parts to Develop, visit 2" });
    button.focus();
    fireEvent.click(button);
    expect(button).toHaveFocus();
    const table = within(develop).getByRole("table", { name: "What it was given" });
    expect(table).toHaveTextContent("Carried feedbacksha256:a7c3d8…not given at visit 1");
    expect(within(table).getByRole("link", { name: "from 2 · Test" })).toHaveAttribute("href", `/dashboard/tasks/${TASK_ID}/activity?run=run-2`);
    expect(await within(table).findByText(/Close the worktree/)).toBeInTheDocument();
    expect(table).toHaveTextContent("Note FOR-N12 kept “Close the worktree.”");
    expect(table).toHaveTextContent("Note FOR-N17 reported (now kept) “Run it as the worker's user.”");
    expect(develop).toHaveTextContent("Given at visit 1 and not here: plan.");
  });

  it("says what the record does not hold, and guesses none of it", async () => {
    const gone = { kept: { run: false, prompt: false, events: false }, role_id: null, backend: null };
    const entries = [
      visit("develop", 1, { runs: [visitRun("gone", "developer", gone)], start_read_from: "ledger" }),
      visit("test", 1, {
        runs: [visitRun("t", "_builtin:run_tests", { ...gone, kept: { run: false, prompt: null, events: false } })],
        engine: [fact("tests.result", "engine_ran", { command: "pytest", exit_code: null, timed_out: false }, { commit: null })],
        move_out: move("test", "review", "success", {
          conditions: { default_taken: true, held: [], not_held: [{ condition: "changed:security", value: false }], default_step: "review", passed_over_step: null, not_taken: [] },
        }),
      }),
      visit("review", 1, { move_out: move("review", "merge", "move", { made_by: "override", actor: "cli", reason: "move" }) }),
    ];
    const { row } = await renderTimeline(timelinePayload(entries, { instance: null }));
    const develop = row("1 · Develop");
    expect(develop).toHaveTextContent("Who ran it is not on record");
    expect(develop).toHaveTextContent(/First record 11 Nov/);
    expect(develop).toHaveTextContent("How it left this step is not on record.");
    expect(develop).toHaveTextContent("Nothing is on record.");
    expect(develop).toHaveTextContent("What it was given is not on record.");
    expect(develop).toHaveTextContent("Its run is no longer kept");
    expect(within(develop).queryByRole("link")).toBeNull();
    const test = row("2 · Test");
    expect(test).toHaveTextContent("the project's tests");
    expect(test).toHaveTextContent("a commit not on record · no exit status on record");
    expect(test).not.toHaveTextContent("What it was given");
    expect(row("A step not on record")).toHaveTextContent("Which step it leads to is not on record.");
    expect(row("A step not on record")).toHaveTextContent("What had changed is not on record.");
    const review = row("3 · Review");
    expect(review).toHaveTextContent("No run on record");
    expect(review).toHaveTextContent("by an override (move): a person who is not named");
    expect(review).toHaveTextContent("No reason is on record.");
    expect(review).toHaveTextContent("Where the outcome would have led is not on record. It passed over no check.");
    expect(screen.getByText("The workflow it ran through is not on record.")).toBeInTheDocument();
  });

  it("shows what a move rested on, each with its level, who and the commit", async () => {
    const command = () => named("review.command", "engine_saw", "code_reviewer", SECOND, "review");
    const entries = [
      ...storyEntries(),
      visit("review", 2, {
        move_out: move("review", "merge", "approve", {
          visit: 2,
          rested_on: [named("review.verdict", "agent_said", "code_reviewer", SECOND, "review", { visit: 2 }), command(), command(), { kind: "fact", id: "fact-gone", on_record: false }],
        }),
      }),
    ];
    const { row } = await renderTimeline(timelinePayload(entries));
    const merge = within(row("7 · Merge")).getByRole("region", { name: "It rested on" });
    expect(within(merge).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Engine ran the merge, by Foreman, at 3f9c2a1",
      "Policy a setting’s approval, by merge_approval=auto, at 77b2d10 · Merge approval",
      "Engine ran the tests’ result, by Foreman, at 77b2d10 · Test, visit 2",
      "Override a person’s override, by mia, at 77b2d10 · Review",
      "Engine ran the check of what the merge requires, by Foreman, at 77b2d10",
    ]);
    const review = within(row("8 · Review")).getByRole("region", { name: "It rested on" });
    expect(within(review).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Agent said the review’s verdict, by Code reviewer, at 77b2d10",
      "Engine saw a command the review ran, by Code reviewer, at 77b2d10 · Review · 2 times",
      "fact-gone, not on record",
    ]);
  });

  it("says that a move names no fact, and that one written before could not", async () => {
    const entries = [
      visit("develop", 1, { move_out: move("develop", "test", "error") }),
      visit("test", 1, { move_out: move("test", "review", "success", { rested_on: null }) }),
    ];
    const { row } = await renderTimeline(timelinePayload(entries));
    expect(within(row("1 · Develop")).getByText("It names no fact it rested on.")).toBeInTheDocument();
    expect(row("2 · Test")).toHaveTextContent("It names no fact it rested on: it was written before moves named them.");
  });

  it("shows a block, a move and a fact of no visit where they happened", async () => {
    const entries = [
      { kind: "move", ...move(null, "develop", "start") },
      {
        kind: "block",
        at: "2026-11-11T10:40:00Z",
        block_kind: "person",
        scope: "task",
        started: { at: "2026-11-11T10:40:00Z", level: "person_said", actor: "olga", step: "develop", reason: "Wait for the release." },
        ended: null,
      },
      { kind: "fact", ...fact("merge.landed", "person_said", { sha: "3f9c2a1000", target: "main" }, { actor: "olga" }) },
    ];
    const { row } = await renderTimeline(timelinePayload(entries));
    expect(row("Start")).toHaveTextContent("Moved to: Develop by the step: its outcome start");
    expect(row("Blocked")).toHaveTextContent("person · at Develop");
    expect(row("Blocked")).toHaveTextContent("Person said olga: “Wait for the release.”It has not ended.");
    expect(row("On record outside a visit")).toHaveTextContent("Person said olga: merged into main as 3f9c2a1");
  });

  it("says a correction of the recorded merge, from which commit to which, and why", async () => {
    const value = { sha: "b8c0097000", target: "main", reason: "A later commit was named.", earlier: { sha: "3f9c2a1000" } };
    const { row } = await renderTimeline(timelinePayload([{ kind: "fact", ...fact("merge.corrected", "person_said", value, { actor: "olga" }) }]));
    expect(row("On record outside a visit")).toHaveTextContent(
      "olga: corrected the recorded merge from 3f9c2a1 to b8c0097“A later commit was named.”",
    );
  });

  it("opens a long timeline on its last rows, marks where the task is, and keeps focus when the rest is shown", async () => {
    const count = ROWS_SHOWN + 30;
    const { rows, list } = await renderTimeline(timelinePayload(manyVisits(count)));
    expect(rows()).toHaveLength(ROWS_SHOWN);
    expect(list.querySelectorAll('[aria-current="step"]')).toHaveLength(1);
    const now = rows()[ROWS_SHOWN - 1];
    expect(now).toHaveAttribute("aria-current", "step");
    expect(now).toHaveTextContent(`${count} · Develop · now`);
    expect(now).toHaveTextContent("Still at this step.");
    const button = screen.getByRole("button", { name: "Show the 30 earlier" });
    button.focus();
    fireEvent.click(button);
    expect(rows()).toHaveLength(count);
    expect(button).toHaveFocus();
    expect(button).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(button);
    expect(rows()).toHaveLength(ROWS_SHOWN);
  });

  it("is read only while its tab is open, and again with the task, taking no row away from what is read", async () => {
    let count = ROWS_SHOWN + 5;
    const { rows, fetchImpl } = await renderTimeline(() => timelinePayload(manyVisits(count)), {
      [TASK_URL]: taskDetail({ status: "in_progress", awaiting_human_gate: false, blocked_kind: null }),
    });
    expect(reads(fetchImpl)).toBe(1);
    const first = rows()[0].querySelector("h3").textContent;
    count += 1;
    await waitFor(() => expect(fetchImpl.EventSource.sources.length).toBeGreaterThan(0));
    for (const source of fetchImpl.EventSource.sources) source.emit({ type: "event", event: { task_id: TASK_ID }, task_id: TASK_ID });
    await waitFor(() => expect(rows()).toHaveLength(ROWS_SHOWN + 1), { timeout: 3000 });
    expect(rows()[0].querySelector("h3").textContent).toBe(first);
  });

  it("does not ask for the timeline on another tab", async () => {
    const fetchImpl = createFakeFetch({ ...taskRoutes(), [TIMELINE_URL]: timelinePayload([]) });
    renderApp(`/dashboard/tasks/${TASK_ID}`, fetchImpl);
    await screen.findByRole("link", { name: "Timeline" });
    expect(reads(fetchImpl)).toBe(0);
  });

  const apart = (id, role, step, as = "before_ledger") => ({ id, role_id: role, step, as, status: "completed", started_at: "2026-11-10T12:00:00Z", named_by: [], kept: { run: true } });
  const documentChanged = apart("doc", "_builtin:orchestrator", "document_changed");
  const filingRun = apart("f", "_builtin:orchestrator", "file", "filing");

  it("says of a run before the first record only that, whether a step or Foreman's own record", async () => {
    await renderTimeline(timelinePayload(storyEntries(), { runs_apart: [filingRun, documentChanged] }));
    const line = screen.getByText(/^1 run of this task started before its first record\./);
    expect(within(line).getByRole("link", { name: "Open Activity" })).toHaveAttribute("href", `/dashboard/tasks/${TASK_ID}/activity`);
    expect(document.body).not.toHaveTextContent(/steps? ran|were kept/);
  });

  it("reads a task with only its filing and Foreman's own records as not started", async () => {
    renderApp(PATH, createFakeFetch({ ...taskRoutes(), [TIMELINE_URL]: timelinePayload([], { instance: null, runs_apart: [filingRun, documentChanged] }) }));
    expect(await screen.findByText(/^Nothing has run on this task yet\. Filed 10 Nov/)).toBeInTheDocument();
    expect(screen.getByText(/^Foreman made 1 record about this task\./)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/steps? ran|were kept|No move or fact|before its first record/);
  });

  it("says of a task that ran with no move or fact on record that there is none, not why", async () => {
    const runs = [apart("old-dev", "developer", "develop"), apart("old-test", "_builtin:run_tests", "test")];
    renderApp(PATH, createFakeFetch({ ...taskRoutes(), [TIMELINE_URL]: timelinePayload([], { instance: null, runs_apart: runs }) }));
    expect(await screen.findByText("No move or fact of this task is on record.")).toBeInTheDocument();
    expect(screen.getByText(/^2 runs of this task are on record\./)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/Nothing has run|were kept/);
  });

  it("says when nothing has run, and shows a refusal as a sentence", async () => {
    const filing = { id: "f", as: "filing", started_at: "2026-11-10T09:00:00Z", kept: { run: true } };
    const first = renderApp(PATH, createFakeFetch({ ...taskRoutes(), [TIMELINE_URL]: timelinePayload([], { instance: null, runs_apart: [filing] }) }));
    expect(await screen.findByText(/^Nothing has run on this task yet\. Filed 10 Nov/)).toBeInTheDocument();
    first.unmount();
    renderApp(PATH, createFakeFetch({ ...taskRoutes(), [TIMELINE_URL]: reply(500, { error: "The database is away", code: "internal" }) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The database is away");
  });

  it("leads to the task's path on its workflow", async () => {
    await renderTimeline(timelinePayload(storyEntries()));
    expect(await screen.findByRole("link", { name: "See its path on the workflow" })).toHaveAttribute(
      "href",
      `/dashboard/projects/foreman/settings/workflow?task=${TASK_ID}`,
    );
  });
});
