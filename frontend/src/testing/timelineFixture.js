// The timeline of FOR-14 as GET /tasks/{id}/timeline returns it
// (foreman/domain/timeline.py), with the story of docs/design/navigation-draft/09.
import { TASK_ID } from "./taskFixture";

export const TIMELINE_URL = `GET /api/v1/tasks/${TASK_ID}/timeline`;
export const FIRST = "a41c0e2000000000000000000000000000000000";
export const SECOND = "77b2d10000000000000000000000000000000000";
export const MERGED = "3f9c2a1000000000000000000000000000000000";

const at = (time) => `2026-11-11T${time}:00Z`;
let ids = 0;

export function fact(name, level, value, fields = {}) {
  ids += 1;
  const { commit = SECOND, ...rest } = fields;
  return { id: `fact-${ids}`, seq: ids, at: at("10:30"), name, level, actor: "foreman", run_id: null, subject: commit ? { commit } : {}, value, ...rest };
}

export function move(from, to, outcome, fields = {}) {
  ids += 1;
  return {
    id: `tr-${ids}`,
    seq: ids,
    at: at("10:31"),
    from_step: from,
    to_step: to,
    outcome,
    made_by: "step",
    actor: null,
    reason: null,
    subject: SECOND,
    run_id: null,
    visit: 1,
    conditions: null,
    led_to: null,
    rested_on: [],
    passed_over: [],
    ...fields,
  };
}

/** A record a move names, as the timeline shows it. */
export function named(name, level, actor, commit, step, fields = {}) {
  ids += 1;
  return { kind: "fact", id: `named-${ids}`, on_record: true, name, level, actor, subject: commit ? { commit } : {}, step, visit: 1, at: at("10:30"), ...fields };
}

export function visitRun(id, role, fields = {}) {
  return {
    id,
    role_id: role,
    backend: role.startsWith("_builtin:") ? "builtin" : "claude_code",
    model: null,
    cost_usd: null,
    started_at: at("10:02"),
    start_read_from: "step_started",
    given: [],
    sent: [],
    added: [],
    kept: { run: true, prompt: role.startsWith("_builtin:") ? null : true, events: true },
    ...fields,
  };
}

export function visit(step, number, fields = {}) {
  return {
    kind: "visit",
    step,
    visit: number,
    shares_number: false,
    run_id: null,
    runs: [],
    started_at: at("10:02"),
    start_read_from: "step_started",
    ended_at: at("10:31"),
    open: false,
    started_from: null,
    subject: SECOND,
    given: null,
    engine: [],
    said: [],
    moves: [],
    move_out: null,
    ...fields,
  };
}

const part = (name, digest, fields = {}) => ({ name, place: "section", digest, size: 100, change: null, ...fields });

/** What a run was given, as the visit's `given` and as the run's own fact. */
function given(runId, parts, fields = {}) {
  const value = { digest: "ffff00", size: 900, parts, files: [], resumes_session: false };
  return {
    given: { run_id: runId, read_from: "prompt", compared_with_visit: null, compared_with_run: null, parts, removed: [], ...fields },
    run: { given: [fact("step.given", "engine_ran", value, { run_id: runId, at: at("10:02") })] },
  };
}

export function timelinePayload(entries, fields = {}) {
  return {
    database: "postgresql://foreman",
    task: { id: TASK_ID, project_id: "foreman", task_key: "FOR-14", title: "", status: "done", workflow_current_step: null, open_visit: null },
    instance: {
      id: "wfi-1",
      workflow_id: "development",
      digest: "60d7715aaaa",
      chosen_by: "rule",
      rule_position: 1,
      rule_text: "type fix → development",
      started_at: at("10:01"),
      ended_at: null,
    },
    entries,
    runs_not_kept: [],
    runs_apart: [],
    ...fields,
  };
}

/** The drawing's story: developed twice, past the security review, moved past the review by a person, merged. */
export function storyEntries() {
  const first = given("run-1", [part("template", "5e0a91aa", { records: [{ kind: "role", id: "developer" }] }), part("git_status", "00", { size: 0 }), part("plan", "77aa")]);
  const second = given(
    "run-3",
    [
      part("previous_feedback", "a7c3d8aa", { change: "added", records: [{ kind: "run", id: "run-2" }] }),
      part("notes", "3d7710aa", { change: "changed", records: [{ kind: "note", id: "note-12" }, { kind: "note", id: "note-17" }] }),
    ],
    { compared_with_visit: 1, compared_with_run: "run-1", removed: ["plan", "git_status"] },
  );
  return [
    visit("develop", 1, {
      runs: [visitRun("run-1", "developer", { cost_usd: 0.84, ...first.run })],
      given: first.given,
      engine: [fact("step.changes", "engine_saw", { from_sha: "0", to_sha: FIRST, files: [], files_total: 2, added: 40, removed: 7 }, { commit: FIRST })],
      said: [
        fact("report.claims", "agent_said", {
          kind: "developer_report",
          summary: "The reclaim skips a leased tree.",
          criteria: [{ criterion: "a", verified: true }, { criterion: "b", verified: true }, { criterion: "c", verified: false }],
          not_verified: [],
        }, { actor: "developer" }),
      ],
      move_out: move("develop", "test", "done"),
    }),
    visit("test", 1, {
      runs: [visitRun("run-2", "_builtin:run_tests")],
      engine: [
        fact("tests.result", "engine_ran", {
          command: "pytest -q",
          exit_code: 1,
          timed_out: false,
          worker: "worker-a",
          counts: { tests: 1412, failed: 2, skipped: 0 },
          output_tail: "2 failed, 1410 passed",
        }, { commit: FIRST }),
      ],
      move_out: move("test", "develop", "failure"),
    }),
    visit("develop", 2, {
      runs: [visitRun("run-3", "developer", { cost_usd: 0.41, ...second.run })],
      given: second.given,
      move_out: move("develop", "test", "done"),
    }),
    visit("test", 2, {
      runs: [visitRun("run-4", "_builtin:run_tests")],
      engine: [fact("tests.result", "engine_ran", { command: "pytest -q", exit_code: 0, timed_out: false })],
      move_out: move("test", "review", "success", {
        conditions: {
          trigger: "completion:success",
          default_taken: true,
          held: [],
          not_held: [{ condition: "changed:security", value: false }],
          default_step: "review",
          passed_over_step: null,
          not_taken: [{ step: "security_review", why: [{ condition: "changed:security", value: false }] }],
          changes: {
            head: SECOND,
            groups: { security: ["src/auth/**"] },
            paths: [],
            paths_total: 0,
            other_paths: ["src/worktrees.py"],
            other_paths_total: 1,
          },
        },
      }),
    }),
    visit("review", 1, {
      runs: [visitRun("run-5", "code_reviewer", { backend: "codex" })],
      engine: [fact("review.command", "engine_saw", { command: "pytest a", cited_as: "tests", exit_code: 0, failed: false })],
      said: [
        fact("review.verdict", "agent_said", { outcome: "deny", review_kind: "code" }, { actor: "code_reviewer" }),
        fact("review.tests", "agent_said", [], {
          actor: "code_reviewer",
          checks: [
            { command: "pytest a", said: "passed", engine_saw: { exit_code: 0 }, check: "confirmed" },
            { command: "npm test", said: "passed", engine_saw: null, check: "not_seen" },
          ],
        }),
      ],
      move_out: move("review", "merge_approval", "move", {
        made_by: "override",
        actor: "mia",
        reason: "The rename asked for is cosmetic.",
        led_to: { step: "develop", outcome: "deny", status: "in_progress" },
        passed_over: [{ check: "code_review", commit: SECOND }],
        revoked: false,
      }),
    }),
    visit("merge_approval", 1, {
      runs: [visitRun("run-6", "_builtin:human_gate")],
      move_out: move("merge_approval", "merge", "approve", { made_by: "policy", actor: "merge_approval=auto" }),
    }),
    visit("merge", 1, {
      runs: [visitRun("run-7", "_builtin:merge")],
      engine: [
        fact("merge.guard", "engine_ran", { passed: true, requirements: [] }, {
          guard: {
            met_by_engine: [{ name: "tests_passed", level: "engine_ran", subject: SECOND }],
            met_by_said: [{ name: "merge_approved", level: "policy", actor: "merge_approval=auto" }],
            passed_over: [{ name: "code_review", passed_over_by: "mia" }],
            unmet: [],
            not_applicable: [],
          },
        }),
        fact("merge.landed", "engine_ran", { sha: MERGED, target: "main" }, { commit: MERGED }),
      ],
      move_out: move("merge", null, "success", {
        rested_on: [
          named("merge.landed", "engine_ran", "_builtin:merge", MERGED, "merge"),
          named("approve", "policy", "merge_approval=auto", SECOND, "merge_approval", { kind: "move" }),
          named("tests.result", "engine_ran", "_builtin:run_tests", SECOND, "test", { visit: 2 }),
          named("move", "override", "mia", SECOND, "review", { kind: "move" }),
          named("merge.guard", "engine_ran", "_builtin:merge", SECOND, "merge"),
        ],
      }),
    }),
  ];
}

/** `count` visits, one after another, the last of them where the task is now. */
export function manyVisits(count) {
  return Array.from({ length: count }, (_, index) => {
    const now = index === count - 1;
    return visit("develop", index + 1, {
      runs: [visitRun(`many-${index + 1}`, "developer")],
      open: now,
      ended_at: now ? null : at("10:31"),
      move_out: now ? null : move("develop", "develop", "done"),
    });
  });
}
