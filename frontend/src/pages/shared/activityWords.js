import { formatCount, formatDuration, humanize, plural, shortSha } from "../../ui/format";

// One vocabulary for what happened, used wherever activity is shown: the
// task's Activity tab, its Agent side bar and Overview, the decision box and
// the sprint's Activity. The same run reads the same everywhere.
//
// A run reaches the page in two shapes: the runs list (`step`, `backend`)
// and the task's own record (`workflow_step`, `agent_backend`). Both are read.

/** Who acts when no agent and no person does: the engine, by the product's name. */
export const FOREMAN = "Foreman";

const BUILTIN = "_builtin:";
const HUMAN_GATE = "_builtin:human_gate";
const MARK_DONE = "_builtin:mark_done";
const TESTS = "_builtin:run_tests";
const MERGE = "_builtin:merge";
export const ORCHESTRATOR = "_builtin:orchestrator";
const ANSWER = "_builtin:answer";
const PEOPLE = new Set(["human", "dashboard", "cli"]);
const ENGINE_BACKENDS = new Set(["builtin", "orchestrator", "engine"]);

const backendOf = (run) => run.backend ?? run.agent_backend ?? "";
const roleOf = (run) => String(run.role_id ?? "");

/** The step a run belongs to. */
export const stepOf = (run) => run.step ?? run.workflow_step ?? "";

// What Foreman records as who asked when no name was given: the channel, not a user.
const CHANNELS = new Set(["", "human", "dashboard", "cli", "api", "unknown"]);

/** A recorded actor as the page names them: their name, or "a user" when only the channel was recorded. */
export function userName(actor) {
  const value = String(actor ?? "").trim();
  return CHANNELS.has(value.toLowerCase()) ? "a user" : value;
}

/**
 * A merge a person made outside the engine and recorded with `foreman task
 * done --merged`: a run of the merge step by a person, not by Foreman.
 */
export function mergedByHand(run) {
  return roleOf(run) === MERGE && PEOPLE.has(backendOf(run));
}

/** A merge step that succeeded, whoever made it. Every other run may name a commit too: the one it ran on. */
export function landedMerge(run) {
  return roleOf(run) === MERGE && String(run.outcome || "").toLowerCase() === "success";
}

/** The commit a merge by hand landed as, from its record. */
export function handMergeCommit(run) {
  return run.record?.fields?.sha ?? run.step_commit ?? null;
}

/** Who did a run: a model, Foreman, a user (by name where the task records it). */
export function runBy(run, task = null) {
  // What a person did by hand names them.
  if (run.source === "event") return userName(run.actor);
  const backend = backendOf(run);
  const role = roleOf(run);
  // A person's decision at a gate and a person's merge name who it was, where it was recorded.
  if (PEOPLE.has(backend) && (role === HUMAN_GATE || role === MERGE)) {
    return userName(run.actor ?? run.record?.fields?.merged_by);
  }
  if (role === HUMAN_GATE) return FOREMAN;
  if (backend === "api") return task?.source?.system ? `${task.source.system}, through the API` : "the API";
  // An answer to an agent's question names who gave it, where it was recorded.
  if (role === ANSWER) {
    const name = run.record?.fields?.answered_by;
    return name ? userName(name) : "a user";
  }
  if (PEOPLE.has(backend) || role === "human") {
    const name = task?.created_by;
    if (run.outcome === "file" && name && name !== "human") return name;
    return "a user";
  }
  if (run.outcome === "file") return "an agent";
  if (ENGINE_BACKENDS.has(backend) || role.startsWith(BUILTIN)) return FOREMAN;
  return run.model || backend;
}

/**
 * Who did a run, by role: an agent's run names its role ("Developer",
 * "Code reviewer"), with the model in `title` for the hover; everyone else
 * is named as `runBy` names them. `{ text, title }`.
 */
export function runRole(run, task = null) {
  const by = runBy(run, task);
  const role = roleOf(run);
  const agent = run.source !== "event" && role && !role.startsWith(BUILTIN) && (by === run.model || by === backendOf(run));
  return agent ? { text: humanize(role), title: run.model || backendOf(run) } : { text: by, title: "" };
}

/** Who did it, as the activity's By filter names them (`who` from the API): a role, Foreman, users. */
export function whoWord(who) {
  if (who === "foreman") return FOREMAN;
  if (who === "user") return "Users";
  return humanize(who);
}

const GOOD = new Set(["done", "pass", "passed", "approve", "approved", "merged", "committed", "success", "succeeded", "completed", "complete", "accepted", "answered"]);
const BAD = new Set(["fail", "failed", "failure", "error", "errored", "reject", "rejected", "timeout", "timed_out", "cancelled", "cancel", "killed", "stopped"]);
const BACK = new Set(["steer", "deny", "denied", "changes_requested", "request_changes", "conflict", "blocked", "paused", "ask"]);

/** The colour an outcome is shown in: `passed`, `failed`, `attention` or `idle`. Its word says it too. */
export function outcomeTone(outcome) {
  const value = String(outcome || "").toLowerCase();
  if (GOOD.has(value)) return "passed";
  if (BAD.has(value)) return "failed";
  if (BACK.has(value)) return "attention";
  return "idle";
}

// Outcomes as a person says them once they happened.
const OUTCOME_WORDS = {
  approve: "Approved",
  reject: "Rejected",
  steer: "Sent back",
  deny: "Sent back",
  denied: "Sent back",
  request_changes: "Changes requested",
  changes_requested: "Changes requested",
  pass: "Passed",
  fail: "Failed",
  failure: "Failed",
  error: "Failed",
  conflict: "Merge conflict",
  updated: "Brought up to date",
  paused: "Asked a user",
  ask: "Asked a question",
  answered: "Answered",
  go: "Routed",
  file: "Filed",
  created: "Filed",
  cancel: "Cancelled",
};

const MODEL_SOURCES = {
  role: "set by the role",
  project_default: "the project's default",
  override: "set for this task",
  task_override: "set for this task",
};

/**
 * Why a step ran on its model, from its `workflow.model_selected` facts: set
 * by the role, the project or the task, or taken from the role's models
 * (where it moved up after failures of its own work, or not yet).
 */
export function modelSourceWords(data) {
  const source = data?.source;
  if (source === "ladder") {
    return data.moves_up > 0
      ? "moved up the role's models after failures of its own work"
      : "the role's first model, or the one this task starts on";
  }
  return MODEL_SOURCES[source] ?? (source ? humanize(source).toLowerCase() : "");
}

/** An outcome or a review decision in words: "approve" is "Approved", "steer" is "Sent back". */
export function outcomeWord(outcome) {
  return OUTCOME_WORDS[String(outcome || "").toLowerCase()] ?? humanize(outcome);
}

/** The outcomes that send a task back to be worked on again. */
export const SENT_BACK = new Set(["steer", "deny", "denied", "changes_requested", "request_changes"]);

/** What a step's success is called: tests pass, a merge merges, the last step closes the task. */
function successWord(role) {
  if (role === TESTS) return "Passed";
  if (role === MERGE) return "Merged";
  if (role === MARK_DONE) return "Closed";
  return "Done";
}

/** The first sentence of a long reason, which is what fits in a row. */
function firstSentence(text) {
  const value = String(text || "").trim();
  if (!value) return "";
  const line = value.split("\n")[0].trim();
  const end = line.search(/[.!?](\s|$)/);
  return end > 0 ? line.slice(0, end + 1) : line;
}

/**
 * Why a run ended as it did, when that is worth a line: a reviewer's or a
 * person's reason for sending it back, a failure's message, a merge conflict,
 * a gate decided by the project setting. Empty when the result says it all.
 */
export function runNote(run) {
  const detail = String(run.outcome_detail || "").trim();
  const outcome = String(run.outcome || "").toLowerCase();
  const role = roleOf(run);
  // The question an agent asked, and the answer it was given, are the point of their rows.
  if (outcome === "ask" || role === ANSWER) return detail;
  if (role === HUMAN_GATE) {
    if (outcome === "approve" && backendOf(run) !== "human") return "By the project setting";
    if (SENT_BACK.has(outcome)) return detail;
    return "";
  }
  if (SENT_BACK.has(outcome) || role === ORCHESTRATOR) return detail;
  if (BAD.has(outcome) || run.status === "failed" || run.status === "killed") return detail;
  if (outcome === "conflict" || outcome === "updated" || outcome === "blocked") return firstSentence(detail);
  return "";
}

/**
 * A run's result: `{ tone, word, note }`. The word is its outcome as a
 * person says it; the note, when there is one, is why (see `runNote`).
 */
export function runResult(run) {
  const outcome = String(run.outcome || "").toLowerCase();
  const role = roleOf(run);
  const note = runNote(run);
  if (role === ORCHESTRATOR && outcome === "success") {
    // A step moving up its role's models after failures of its own work.
    if (/ moves up to /.test(note)) return { tone: "idle", word: "Moved up", note };
    // A route taken where the workflow chose by facts (the line says which facts).
    if (/^(Took the route to |No route's facts held)/.test(note)) return { tone: "idle", word: "Took a route", note };
    // A record the engine kept on the task: of stopping or pausing the step
    // under way, of resuming, or of a command about it (ADR-0037).
    if (/^Engine resumed/i.test(note)) return { tone: "idle", word: "Resumed", note: "" };
    if (/^(Shut down|Paused|Stopped task)/i.test(note)) return { tone: "idle", word: "Interrupted", note: firstSentence(note) };
    return { tone: "idle", word: "Recorded", note: firstSentence(note) };
  }
  if (run.status === "killed") return { tone: "failed", word: "Stopped", note };
  if (outcome === "success" && mergedByHand(run)) return { tone: "passed", word: "Merged by hand", note };
  if (outcome === "success") return { tone: "passed", word: successWord(role), note };
  if (outcome) return { tone: outcomeTone(outcome), word: outcomeWord(outcome), note };
  if (run.status === "running") return { tone: "running", word: "Running", note: "" };
  if (run.status) return { tone: outcomeTone(run.status), word: humanize(run.status), note };
  return { tone: "idle", word: "", note: "" };
}

/**
 * What a test run counted and how it ended: "5,458 passed, 11 skipped",
 * "2 of 1,412 failed", where the step already says it is of tests. Empty when nothing was counted. A run that failed
 * though every test it counted passed says both.
 */
export function testResultWords(counts, passed = true) {
  if (!counts || !Number.isFinite(Number(counts.tests))) return "";
  const failed = Number(counts.failed) || 0;
  const skipped = Number(counts.skipped) || 0;
  const tests = formatCount(counts.tests);
  // The count of tests holds the skipped ones, which did not pass.
  const passes = formatCount(Number(counts.passed ?? counts.tests - failed - skipped));
  const said = [failed ? `${formatCount(failed)} of ${tests} failed` : `${passes} passed`, skipped ? `${formatCount(skipped)} skipped` : ""].filter(Boolean).join(", ");
  return !passed && !failed ? `Failed, though ${said}` : said;
}

const ORDINALS = ["", "first", "second", "third", "fourth", "fifth"];

/** A test as a sentence names it: its suite and its name. */
export const testKey = (test) => `${test.suite ?? ""} ${test.name ?? ""}`.trim();

/**
 * That the tests passed on a commit where the same command had failed, as
 * sentences (the fact `tests.passed_later`); [] for a plain pass. Only a test
 * that failed then and passed now is called unstable: a run that timed out or
 * could not start says nothing about a test.
 */
export function passedLaterSentences(later) {
  if (!later) return [];
  const { run_number: number, failures = [], changed_tests: changed = [] } = later;
  const run = ORDINALS[number] ? `the ${ORDINALS[number]} run` : `run ${number}`;
  const said = failures.map((failure) => {
    if (failure.ended === "timed_out") return "An earlier run timed out, which says nothing about a test.";
    if (failure.ended === "not_run") return "An earlier run could not be started or finished, which says nothing about a test.";
    if (failure.ended === "no_test_named") return "An earlier run failed and no report named a test.";
    if (!failure.not_shown) return "";
    return `An earlier run failed, and the reports do not show that ${plural(failure.not_shown, "test")} that failed in it passed now.`;
  });
  return [
    `Passed on ${run} on this commit, with no change in between.`,
    changed.length ? `${plural(changed.length, "unstable test")}: failed then, passed now.` : "",
    ...new Set(said),
  ].filter(Boolean);
}

const CHECK_OUTCOMES = {
  passed: "passed",
  failed: "failed",
  skipped: "skipped",
  absent: "not in the test report",
  not_matched: "could not be matched",
};

/** What happened to one check of the plan: "skipped", with why where the record says it. */
export const planCheckWords = (check) => `${CHECK_OUTCOMES[check.outcome] ?? check.outcome}${check.detail ? `: ${check.detail}` : ""}`;

/**
 * Whether the plan's test checks are in the report as passed (the fact
 * `tests.plan_checks`): `{ tone, text, checks }`, the checks being those that
 * did not pass or could not be told; null when the plan has none. One Foreman
 * could not match with the report is never said to have passed.
 */
export function planChecksWords(value) {
  const all = value?.checks ?? [];
  if (!all.length) return null;
  const unknown = all.filter((check) => check.outcome === "not_matched");
  const failed = all.filter((check) => !["passed", "not_matched"].includes(check.outcome));
  const of = `of the plan's ${plural(all.length, "test check")}`;
  const text = [
    failed.length ? `${failed.length} ${of} did not pass.` : "",
    unknown.length ? `Foreman could not tell whether ${unknown.length} ${of} ran and passed.` : "",
  ].filter(Boolean);
  return {
    tone: failed.length ? "failed" : unknown.length ? "attention" : "passed",
    text: text.join(" ") || (all.length === 1 ? "The plan's test check ran and passed." : `The plan's ${all.length} test checks all ran and passed.`),
    checks: [...failed, ...unknown],
  };
}

const BEFORE_OUTCOMES = {
  passed: "passed already",
  failed: "failed",
  skipped: "skipped",
  absent: "did not run",
  not_matched: "could not be matched",
  not_run: "not run",
};

/** What happened to one check in the run before the work: "passed already", with where it was shown and why. */
export const checkBeforeWords = (check) =>
  [
    BEFORE_OUTCOMES[check.outcome] ?? check.outcome,
    check.shown_at ? ` at ${shortSha(check.shown_at)}, before the work` : "",
    check.detail ? `: ${check.detail}` : "",
  ].join("");

/**
 * Whether the plan's test checks were shown to fail before the work started
 * (the fact `tests.plan_checks_before`): `{ tone, word, text, checks }`; null
 * when the plan has none. It says that they failed only when each one did.
 */
export function checksBeforeWords(value) {
  const checks = value?.checks ?? [];
  if (!checks.length) return null;
  const count = plural(checks.length, "test check");
  if (value.outcome === "shown") {
    return { tone: "passed", word: "Failed first", text: `The plan's ${count} failed before the work started, as a check must.`, checks };
  }
  if (value.outcome === "sent_back") {
    const bad = checks.filter((check) => ["passed", "skipped", "absent"].includes(check.outcome));
    return {
      tone: "attention",
      word: "Sent back",
      text: `${bad.length} of the plan's ${count} did not fail before the work, so the plan went back to the planner.`,
      checks,
    };
  }
  const why =
    value.why ||
    (value.uncommitted
      ? "they ran in a working copy with uncommitted changes"
      : `Foreman could not tell of ${checks.filter((check) => check.outcome !== "failed").length} of ${checks.length}`);
  return {
    // Not having the setting is the project's choice; a run that did not tell is worth a look.
    tone: value.why ? "idle" : "attention",
    word: "Not shown",
    text: `The plan's ${count} ${checks.length === 1 ? "was" : "were"} not shown to fail before the work started: ${why}.`,
    // With nothing to say of any one of them, the reason is enough.
    checks: value.why && checks.every((check) => check.outcome === "not_run") ? [] : checks,
  };
}

/**
 * How a test run ended, in one sentence, as its log line and the Checks tab
 * say it: "186 tests passed in 2 min 58 s at 6332732", "3 of 186 tests
 * failed (exit code 1) in 12 s at 6332732". Without a report the count is
 * unknown: "Tests passed in 2 min 58 s at 6332732".
 */
export function testRunSentence({ passed, exitCode, report, seconds, sha }) {
  const exit = passed || exitCode === null || exitCode === undefined ? "" : ` (exit code ${exitCode})`;
  const tests = Number(report?.tests ?? NaN);
  let said;
  if (!Number.isFinite(tests)) {
    said = passed ? "Tests passed" : `Tests failed${exit}`;
  } else {
    const noun = tests === 1 ? "test" : "tests";
    const failed = Number(report.failed) || 0;
    const skipped = Number(report.skipped) || 0;
    // The count of tests holds the skipped ones, which did not pass.
    const passes = Number(report.passed ?? tests - failed - skipped);
    if (passed) said = `${formatCount(passes)} ${passes === 1 ? "test" : "tests"} passed`;
    else if (failed) said = `${formatCount(failed)} of ${formatCount(tests)} ${noun} failed${exit}`;
    // The command failed though every test it reported passed: a build, or a
    // second suite that wrote no report.
    else said = `Tests failed${exit}; the ${formatCount(passes)} reported passed`;
    if (skipped) said += ` (${formatCount(skipped)} skipped)`;
  }
  const took = seconds === null || seconds === undefined ? "" : formatDuration(seconds);
  return [said, took ? `in ${took}` : "", sha ? `at ${shortSha(sha)}` : ""].filter(Boolean).join(" ");
}

/**
 * How a step of a task ended, as its Activity says it: a run's result, but
 * a step that made a commit says "Committed", and a gate the project's
 * setting decided says "Approved by setting" in no colour, since no one
 * looked. A test step says what it counted: "1,598 passed, 1 skipped".
 * `earlier` is the run before it, whose commit it is compared with.
 */
export function stepOutcome(run, earlier = null, { commitShown = false } = {}) {
  const result = runResult(run);
  const role = roleOf(run);
  const counted = role === TESTS ? testResultWords(run.tests, result.tone === "passed") : "";
  if (counted && result.word) return { ...result, word: counted };
  const outcome = String(run.outcome || "").toLowerCase();
  if (role === HUMAN_GATE && backendOf(run) !== "human" && outcome === "approve") {
    return { ...result, tone: "idle", word: "Approved by setting" };
  }
  if (role === HUMAN_GATE && backendOf(run) === "human" && outcome === "approve") {
    const said = approvalWords(run, commitShown);
    return { ...result, word: said.word, note: [result.note, said.note].filter(Boolean).join(" ") };
  }
  const before = earlier ? (earlier.step_commit ?? earlier.commit_sha ?? null) : null;
  if (outcome === "done" && !role.startsWith(BUILTIN) && run.commit_sha && run.commit_sha !== before) {
    return { ...result, word: "Committed" };
  }
  return result;
}

/**
 * A person's approval, with the version it was recorded against (the run's
 * `gate_version`): "Approved at abc1234" when the request named it,
 * "Approved (recorded at abc1234)" when it did not. Where the row already
 * shows the commit (`commitShown`), it is not said again: "Approved", or
 * "Approved, version not named", with the commit on hover.
 */
function approvalWords(run, commitShown) {
  const version = run.gate_version ?? null;
  const commit = version?.branch_sha ?? null;
  const at = commit ?? version?.fingerprint ?? run.commit_sha ?? null;
  // A decision from before versions were kept is taken as named: nothing says otherwise.
  const named = version ? Boolean(version.named) : true;
  if (!at) return { word: "Approved" };
  const plan = !commit && Boolean(version?.fingerprint);
  const what = plan ? `plan ${shortSha(at)}` : shortSha(at);
  if (commitShown && !plan) {
    return named
      ? { word: "Approved" }
      : { word: "Approved, version not named", note: `Recorded at ${what}: the approval did not name the version it saw.` };
  }
  return { word: named ? `Approved at ${what}` : `Approved (recorded at ${what})` };
}

export function runSeconds(run) {
  return run.duration_ms === null || run.duration_ms === undefined ? null : run.duration_ms / 1000;
}

/** How long a run took, said only when it was long enough to matter (a second or more). */
export function runTook(run) {
  const seconds = runSeconds(run);
  return seconds !== null && seconds >= 1 ? formatDuration(seconds) : "";
}

// What a person did to a task by hand, as a sprint's activity lists it.
const BY_HAND = {
  closed: { tone: "idle", word: "Closed by hand" },
  cancelled: { tone: "failed", word: "Cancelled" },
  unblocked: { tone: "idle", word: "Unblocked" },
  "merge corrected": { tone: "idle", word: "Recorded merge corrected" },
};

const REVIEWER = /review/;

/**
 * What happened, in a sprint's activity: a short phrase that names its step,
 * so a row needs no step column. "Developed", "Tests passed", "Approved",
 * "Sent back", "Merged", "Merge conflict", "Blocked", "Closed by hand".
 * `{ tone, word, why, short }`; `why` is the reason, shown on hover, and
 * `short`, where there is one, the word beside the role on a phone.
 */
export function stepEvent(item) {
  if (item.source === "event") {
    const hand = BY_HAND[item.outcome] ?? { tone: "idle", word: humanize(item.outcome) };
    return { ...hand, why: String(item.outcome_detail || "").trim() };
  }
  const result = runResult(item);
  const outcome = String(item.outcome || "").toLowerCase();
  const role = roleOf(item);
  const step = stepOf(item);
  const why = result.note;
  const as = (word) => ({ tone: result.tone, word, why });
  if (role === TESTS) {
    if (outcome === "success" || BAD.has(outcome)) return as(testRunSentence({ passed: outcome === "success", report: item.tests }));
  }
  if (REVIEWER.test(role) || REVIEWER.test(step)) {
    if (BAD.has(outcome) || item.status === "failed") return { ...as("Review failed"), short: "Failed" };
    return as(result.word);
  }
  if (role === HUMAN_GATE && backendOf(item) !== "human" && outcome === "approve") {
    return { tone: "idle", word: "Approved by setting", why };
  }
  if (role === MERGE || role === HUMAN_GATE || role === ORCHESTRATOR) return as(result.word);
  if (outcome === "done") {
    if (step === "develop" || role === "developer") return as("Developed");
    return as(step ? `${humanize(step)} done` : "Done");
  }
  return as(result.word);
}
