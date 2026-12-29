import { ENGINE_STATES } from "../../api/workspace";
import { holdStage, stageOf } from "../sprint/taskStage";
import { formatDuration, formatSince, humanize, plural, shortSha } from "../../ui/format";
import { workerSilent } from "../shared/doingWords";
import { FOREMAN, handMergeCommit, mergedByHand, outcomeTone, outcomeWord, runResult, runRole, runTook, SENT_BACK, stepOutcome, testResultWords, testRunSentence } from "../shared/activityWords";

// How the task page puts what the API says into words (design 05, 12, 13,
// 14). Pure functions, so each sentence is tested on its own.

const HUMAN_GATE = "_builtin:human_gate";
const MARK_DONE = "_builtin:mark_done";
const TESTS = "_builtin:run_tests";
const MERGE = "_builtin:merge";
const ORCHESTRATOR = "_builtin:orchestrator";
const ROUTE = "_builtin:route";
const BUILTIN = "_builtin:";

/** The kinds of decision a task can wait for (design README, "Needs you"). */
export const DECISIONS = {
  merge: "merge",
  plan: "plan",
  gate: "gate",
  accept: "accept",
  unblock: "unblock",
  question: "question",
};

/** The default branch a task merges into, as the checks name it. */
export function defaultBranchOf(checks) {
  return checks?.facts?.branch?.default_branch || "the default branch";
}

/**
 * What the task waits for a person to decide, or null when it waits for
 * nobody: `{ kind, question, approve, sendBack }`. `approve` and `sendBack`
 * are the two buttons' words; `sendBack.ask` is what the dialog asks for.
 */
export function decisionOf(task, checks) {
  if (task.status === "triage") {
    return {
      kind: DECISIONS.accept,
      question: "Accept this task?",
      approve: "Accept",
      sendBack: {
        label: "Decline",
        title: "Decline this task",
        ask: "Why it is declined (optional)",
        required: false,
      },
    };
  }
  if (task.status !== "blocked") return null;
  if (task.blocked_kind === "question" && task.question) {
    // An agent asked: the question and its options are the decision, and the
    // person answers with one of them or in their own words.
    return {
      kind: DECISIONS.question,
      question: task.question.question,
      detail: `${task.question.role_id ? humanize(task.question.role_id) : "An agent"} asked this at ${humanize(task.question.step)}.`,
      approve: "Answer",
      sendBack: null,
    };
  }
  if (task.blocked_kind === "gate" || task.awaiting_human_gate) {
    const sendBack = {
      label: "Send back",
      title: "Send back",
      ask: "Guidance for the agent",
      required: true,
      effect: "The task goes back to the step the workflow names for a refusal.",
    };
    if (task.gate_policy === "merge_approval") {
      return {
        kind: DECISIONS.merge,
        question: `Approve the merge into ${defaultBranchOf(checks)}?`,
        approve: "Approve merge",
        sendBack,
      };
    }
    if (task.gate_policy === "plan_approval") {
      return { kind: DECISIONS.plan, question: "Approve this plan?", approve: "Approve plan", sendBack };
    }
    const step = task.workflow_current_step ? humanize(task.workflow_current_step).toLowerCase() : "this step";
    return { kind: DECISIONS.gate, question: `Approve ${step}?`, approve: "Approve", sendBack };
  }
  const reason = (task.blocked_reason || "").trim();
  // The first sentence of a reason is its heading; the rest is the detail.
  const cut = reason.search(/\.\s/);
  const first = cut === -1 ? reason : reason.slice(0, cut + 1);
  const rest = cut === -1 ? "" : reason.slice(cut + 1).trim();
  const heading = /^not merged:/i.test(first) ? first : `Blocked: ${first}`;
  return {
    kind: DECISIONS.unblock,
    question: reason ? heading : "Blocked, and no reason was recorded",
    detail: rest,
    approve: "Unblock",
    sendBack: {
      label: "Send back",
      title: "Send back with guidance",
      ask: "Guidance for the agent",
      required: true,
      effect: "The task goes back to the queue and its workflow starts again from the first step.",
    },
  };
}

// ── Runs ─────────────────────────────────────────────────────────────────
// Who did a run and how it ended are said the same way everywhere
// (`pages/shared/activityWords.js`).

function runTime(run) {
  return run.started_at || run.created_at || "";
}

/**
 * Why the task is at a step it was sent back to, in the words Activity uses
 * for those outcomes, or "" when it got here by moving forward. The run that
 * sent it back is the latest one, and it ran at another step: "Sent back:
 * merge conflict", "Sent back by review", "Tests failed".
 */
function sentBackWhy(runs, stepId) {
  const latest = [...runs].filter((run) => run.workflow_step && run.role_id !== ORCHESTRATOR).pop();
  if (!latest || latest.workflow_step === stepId) return "";
  const outcome = String(latest.outcome || "").toLowerCase();
  if (outcome === "conflict") return "Sent back: merge conflict";
  if (SENT_BACK.has(outcome)) return latest.role_id === HUMAN_GATE ? "Sent back by a user" : "Sent back by review";
  if (latest.role_id === TESTS && outcomeTone(outcome) === "failed") return "Tests failed";
  return "";
}

const lowerFirst = (text) => text.charAt(0).toLowerCase() + text.slice(1);

const outcomeOf = (run) => String(run.outcome || "").toLowerCase();

/** Whether a run ends the attempt of the one before it: a gate's decision after its pause, the record of the way a route took. */
function endsAttempt(run, before) {
  if (before?.workflow_step !== run.workflow_step) return false;
  if (run.role_id === ORCHESTRATOR) return before.role_id === ROUTE;
  return run.role_id === HUMAN_GATE && before.role_id === HUMAN_GATE && outcomeOf(before) === "paused";
}

/**
 * The runs that are attempts at the workflow's steps, oldest first. The
 * engine's own records at a step (the route it took after it, a move up its
 * role's models) are not the step's work: a step is said by its own runs, and by
 * a record only where it has none, or is a route, whose record says which way it took.
 */
function attemptsOf(runs, steps) {
  const byId = new Map(steps.map((step) => [step.id, step]));
  const worked = new Set(runs.filter((run) => run.role_id !== ORCHESTRATOR).map((run) => run.workflow_step));
  const attempts = [];
  for (const run of runs) {
    const step = byId.get(run.workflow_step);
    if (!step) continue;
    if (run.role_id === ORCHESTRATOR && step.role !== ROUTE && worked.has(step.id)) continue;
    if (endsAttempt(run, attempts[attempts.length - 1])) attempts.pop();
    attempts.push(run);
  }
  return attempts;
}

/** What the step the task is at says of it: `{ tone, word, title }`. */
function hereResult(task, step, engine, runs) {
  if (task.status === "blocked") {
    return task.blocked_kind === "gate" || task.blocked_kind === "question" || step.role === HUMAN_GATE
      ? { tone: "attention", word: "Waiting for you" }
      : { tone: "failed", word: "Blocked here" };
  }
  // The same rule as the task's stage: a user's hold first (ADR-0043),
  // then Running while a step of it runs, else waiting for its turn.
  const held = holdStage(task);
  // Sent to a worker that has not taken it, or on one that is not heard from.
  if (!held && (task.running?.queued || workerSilent(task.running))) {
    const { tone, status } = stageOf(task, engine);
    return { tone, word: status };
  }
  if (held) return { tone: held.tone, word: `${held.word} here`, title: held.title };
  if (task.step_running || (engine?.task_id === task.id && engine.state === ENGINE_STATES.running)) return { tone: "running", word: "Running" };
  const why = sentBackWhy(runs, step.id);
  const word = task.run_next ? "Runs next" : "Waiting here";
  const after = engine?.task_key || engine?.task_id;
  const noWorker = engine && engine.state !== ENGINE_STATES.running;
  const title = task.run_next ? "" : noWorker ? "No worker runs this project." : after ? `Foreman runs it after ${after}` : "";
  return { tone: "idle", word: why ? `${word}, ${lowerFirst(why)}` : word, title };
}

/** How an attempt ended: `{ tone, word, sha }`. `last` says that it is its step's last one. */
function endedResult(run, step, runs, { checks, last }) {
  const outcome = stepOutcome(run);
  // No one looked: the project's setting decided, as its Activity row says.
  if (outcome.word === "Approved by setting") return outcome;
  const { tone, word } = runResult(run);
  // A run records the branch head it finished at. A step "committed" only
  // when it is a step that writes code (an agent's step that ended done)
  // and that head is not the one the run before it left, as the Activity
  // tab says it (`stepOutcome`). A review records the head it reviewed,
  // which moves when the merge step brings the branch up to date.
  const before = runs.filter((other) => other.commit_sha && runTime(other) < runTime(run)).pop();
  if (outcomeOf(run) === "done" && !step.role.startsWith(BUILTIN) && run.commit_sha && run.commit_sha !== before?.commit_sha) {
    return { tone, word: "Committed", sha: shortSha(run.commit_sha) };
  }
  // A merge says the commit it landed as.
  const branch = checks?.facts?.branch;
  const landed = mergedByHand(run)
    ? handMergeCommit(run)
    : last && step.role === MERGE && tone === "passed" && branch?.state === "merged"
      ? branch.merged_as
      : "";
  if (landed) return { tone, word: `${word} as`, sha: shortSha(landed) };
  // A test step says how many tests ran, as its Activity row does.
  return { tone, word: (step.role === TESTS && testResultWords(run.tests, tone === "passed")) || word };
}

/**
 * The steps on Overview (docs/design/look/04-task.html): each attempt at a step
 * in the order they ran, then the steps still ahead. The step that only marks a
 * task done is left out. `[{ id, label, stage, result: { tone, word, sha }, by,
 * took, cost }]`.
 *
 * `stage` is where the task is with it: "here", "ended", "ahead", or "passed"
 * for a step the task went past without running it. `sha` is the commit the
 * words end with.
 */
export function stepRows(task, workflow, engine = null, checks = null) {
  const all = workflow?.steps ?? [];
  const steps = all.filter((step) => step.role !== MARK_DONE);
  const order = new Map(steps.map((step, index) => [step.id, index]));
  // Two recorded at one moment (a merge by hand and its approval) are in the workflow's order.
  const place = (run) => order.get(run.workflow_step) ?? steps.length;
  const runs = [...(task.runs ?? [])].sort((a, b) => runTime(a).localeCompare(runTime(b)) || place(a) - place(b));
  const attempts = attemptsOf(runs, steps);
  const underWay = task.status === "blocked" || task.status === "in_progress";
  const here = underWay ? steps.find((step) => step.id === task.workflow_current_step) : null;
  const latest = attempts[attempts.length - 1] ?? null;
  // The last attempt is the one the task is in, unless it ended and its step waits to run again.
  const inLatest =
    here && latest?.workflow_step === here.id && (task.status === "blocked" || Boolean(task.hold) || latest.status === "running");

  const row = (step, run, stage, result, key) => {
    // By names the role, the model on hover, as every activity list does.
    const who = run ? runRole(run, task) : { text: "", title: "" };
    const byUser = step.role === HUMAN_GATE && task.policy?.[step.policy]?.value !== "auto";
    const by = who.text === "a user" || (!who.text && byUser) ? "A user" : who.text || (step.role.startsWith(BUILTIN) ? FOREMAN : humanize(step.role));
    const running = run?.status === "running";
    return {
      id: key,
      step: step.id,
      label: humanize(step.id),
      stage,
      result,
      by,
      byTitle: who.title,
      // Under a second is not worth saying.
      took: !run ? "" : running ? formatSince(run.started_at) : runTook(run),
      cost: run && !running ? (run.cost_usd ?? null) : null,
    };
  };

  const byId = new Map(steps.map((step) => [step.id, step]));
  const rows = attempts.map((run, index) => {
    const step = byId.get(run.workflow_step);
    if (inLatest && run === latest) return row(step, run, "here", hereResult(task, step, engine, runs), step.id);
    const last = !attempts.slice(index + 1).some((other) => other.workflow_step === step.id);
    return row(step, run, "ended", endedResult(run, step, runs, { checks, last }), run.id ?? `${step.id}-${index}`);
  });
  if (here && !inLatest) rows.push(row(here, null, "here", hereResult(task, here, engine, runs), here.id));

  const closed = task.status === "done" || task.status === "cancelled";
  const reached = here ? order.get(here.id) : closed ? steps.length : -1;
  const tried = new Set(rows.map((each) => each.step));
  steps.forEach((step, index) => {
    if (index > reached) rows.push(row(step, null, "ahead", { tone: "idle", word: "" }, `ahead-${step.id}`));
    else if (!tried.has(step.id)) {
      // Where it would have run: before the first step that comes after it.
      const next = rows.findIndex((each) => order.get(each.step) > index);
      rows.splice(next < 0 ? rows.length : next, 0, row(step, null, "passed", { tone: "idle", word: "Not reached" }, `passed-${step.id}`));
    }
  });
  return rows;
}

// ── Checks: facts and claims ─────────────────────────────────────────────

/** The tests fact as `{ tone, word, detail }`. */
export function testsWords(tests, { placed = false } = {}) {
  // The detail is the sentence the step's log ends with (owner, 2026-11-23).
  // A table with columns for how long and at which commit (`placed`) says them
  // there, and here only what was counted; a failure keeps its exit code.
  const counted = placed && tests?.exit_code === 0 ? testResultWords(tests.counts) : "";
  const said = counted || testRunSentence({
    passed: tests?.exit_code === 0,
    exitCode: tests?.exit_code,
    report: tests?.counts,
    seconds: placed ? null : tests?.duration_seconds,
    sha: placed ? null : tests?.commit,
  });
  switch (tests?.status) {
    case "passed":
      return { tone: "passed", word: "Passed", detail: said };
    case "failed":
      return { tone: "failed", word: "Failed", detail: said };
    case "stale":
      return { tone: "attention", word: "Out of date", detail: `${said}; the branch has moved since` };
    case "uncommitted":
      return { tone: "attention", word: "Not of the commit", detail: `${said}; there were uncommitted changes` };
    default:
      return { tone: "idle", word: "Not run", detail: "" };
  }
}

/** The branch fact against the default branch, as `{ tone, word }`; with `placed`, for a table, `detail` says how it stands to it. */
export function branchWords(branch, { placed = false } = {}) {
  const target = branch?.default_branch || "the default branch";
  if (!branch || branch.state === "no_branch") return { tone: "idle", word: "No branch to compare" };
  if (branch.state === "merged") {
    const merged = { tone: "passed", sha: shortSha(branch.merged_as) };
    return placed ? { ...merged, word: "Merged", detail: `into ${target}` } : { ...merged, word: `Merged into ${target}` };
  }
  if (branch.state === "behind") {
    const behind = `${plural(branch.behind ?? 0, "commit")} behind ${target}`;
    return placed ? { tone: "attention", word: "Behind", detail: behind } : { tone: "attention", word: behind };
  }
  return placed ? { tone: "passed", word: "Up to date", detail: `with ${target}` } : { tone: "passed", word: `Up to date with ${target}` };
}

/** The latest code review among the claims, if any. */
export function codeReview(checks) {
  const reviews = checks?.claims?.reviews ?? [];
  return reviews.find((review) => review.kind === "code") ?? reviews[0] ?? null;
}

/**
 * A review claim as `{ tone, word, detail }`: by its role, as every list names
 * who did a step. `placed` leaves out how long and at which commit, where a
 * table has columns for them.
 */
export function reviewWords(review, { placed = false } = {}) {
  const word = review.decision ? outcomeWord(review.decision) : "No decision";
  const by = review.role_id ? humanize(review.role_id) : review.model;
  const parts = [by ? `by ${by}` : "", !placed && review.duration_seconds ? `in ${formatDuration(review.duration_seconds)}` : ""];
  const sha = shortSha(review.commit);
  if (sha && !placed) parts.push(`at ${sha}`);
  if (review.current === false) parts.push("(the branch has moved since)");
  return {
    tone: outcomeTone(review.decision),
    word: review.kind === "security" ? `Security review: ${word.toLowerCase()}` : word,
    detail: parts.filter(Boolean).join(" "),
  };
}

// "covered" and "unverified" are what the engine records: an approving code
// review of the branch head covers the criteria. The others are from evidence
// recorded before the criteria judge was removed (2026-11-19).
const CRITERION_WORDS = {
  covered: { tone: "passed", word: "Covered by review" },
  unverified: { tone: "idle", word: "Not reviewed yet" },
  passed: { tone: "passed", word: "Met" },
  partial: { tone: "attention", word: "Partly met" },
  failed: { tone: "failed", word: "Not met" },
};

export function criterionWords(status) {
  return CRITERION_WORDS[status] ?? { tone: "idle", word: humanize(status) };
}

// ── Details ──────────────────────────────────────────────────────────────

const POLICY_SOURCES = {
  task_override: "this task",
  task_type_rule: "rule for its type",
  project_default: "project setting",
  built_in_default: "default",
};

const GATE_WORDS = {
  plan_approval: { human: "A user approves plans", auto: "Foreman approves plans" },
  merge_approval: { human: "A user approves merges", auto: "Foreman approves merges" },
};

/**
 * Who decides at the gates this task's workflow has, as
 * `[{ key, text, source }]`. Without the workflow, both gates are named.
 */
export function whoDecides(task, workflow) {
  const policies = task.policy ?? {};
  const gates = workflow
    ? (workflow.steps ?? []).filter((step) => step.role === HUMAN_GATE && step.policy).map((step) => step.policy)
    : Object.keys(GATE_WORDS);
  return [...new Set(gates)]
    .filter((gate) => GATE_WORDS[gate] && policies[gate])
    .map((gate) => ({
      key: gate,
      text: GATE_WORDS[gate][policies[gate].value] ?? `${humanize(gate)}: ${policies[gate].value}`,
      source: POLICY_SOURCES[policies[gate].source] ?? humanize(policies[gate].source),
    }));
}

/**
 * Who decided one gate, as `{ text, source }`, in the words the task's
 * Details use: "Foreman approves merges" and where that comes from
 * ("project setting"). `value` is who decided then (`auto` or `human`);
 * the source is named only while the task's setting still says the same,
 * since a setting can change after the step.
 */
export function gateDecider(task, policy, value) {
  if (!GATE_WORDS[policy]?.[value]) return null;
  const set = (task?.policy ?? {})[policy];
  return {
    text: GATE_WORDS[policy][value],
    source: set && set.value === value ? (POLICY_SOURCES[set.source] ?? humanize(set.source)) : null,
  };
}

/** Who filed the task: a reporter and a system, else who created it. */
export function filedBy(task) {
  const source = task.source;
  if (source && (source.reporter || source.system)) {
    return [source.reporter, source.system ? `via ${source.system}` : null].filter(Boolean).join(" ");
  }
  if (!task.created_by) return "";
  if (task.created_by.startsWith("agent:")) return `the ${humanize(task.created_by.slice(6)).toLowerCase()}`;
  return task.created_by === "human" ? "a user" : humanize(task.created_by).toLowerCase();
}

// ── Overrides for this task ──────────────────────────────────────────────

const GATE_CHOICES = [
  { value: "human", word: "A user decides" },
  { value: "auto", word: "Foreman decides" },
];

/** The two answers a gate override can take, as `[{ value, word }]`. */
export const gateChoices = () => GATE_CHOICES;

/** The human gates of a workflow that name a policy, as `[{ id, policy, label }]`. */
export function overrideGates(workflow) {
  return (workflow?.steps ?? [])
    .filter((step) => step.role === HUMAN_GATE && GATE_WORDS[step.policy])
    .filter((step, index, all) => all.findIndex((other) => other.policy === step.policy) === index)
    .map((step) => ({ id: step.id, policy: step.policy, label: humanize(step.policy) }));
}

/** The agent steps of a workflow, which a model can be chosen for, as `[{ id, role, label }]`. */
export function overrideSteps(workflow) {
  return (workflow?.steps ?? [])
    .filter((step) => !String(step.role).startsWith(BUILTIN))
    .map((step) => ({ id: step.id, role: step.role, label: humanize(step.id) }));
}

/**
 * The models listed in a multi-model ladder on any role used by `workflow`'s
 * agent steps. Empty when no role in the workflow has more than one model.
 */
export function ladderModelsOf(workflow, definitionRoles = []) {
  const usedRoles = new Set(overrideSteps(workflow).map((step) => step.role));
  const defById = Object.fromEntries((definitionRoles ?? []).map((role) => [role.id, role]));
  const wfById = Object.fromEntries((workflow?.roles ?? []).map((role) => [role.id, role]));
  const found = [];
  for (const roleId of usedRoles) {
    const defModels = defById[roleId]?.models;
    const wfLadder = wfById[roleId]?.model_ladder;
    const list =
      Array.isArray(defModels) && defModels.length > 1
        ? defModels
        : Array.isArray(wfLadder) && wfLadder.length > 1
          ? wfLadder
          : [];
    for (const model of list) {
      if (model && !found.includes(model)) found.push(model);
    }
  }
  return found;
}

/** What the task overrides for a gate now: `"human"`, `"auto"` or `""` for nothing. */
export function currentGateOverride(task, policy) {
  const overrides = task.executor_overrides ?? {};
  return overrides.policy?.[policy] ?? overrides.gates?.[policy] ?? "";
}

/** The model the task has every step start on among its role's models, or `""` for the first of each. */
export function currentStart(task) {
  const start = task.executor_overrides?.ladder_start;
  return typeof start === "string" ? start : "";
}

/**
 * The `executor_overrides` object to send: what the task has now, with the
 * given gates (`{ policy: "human" | "auto" | "" }`), step models
 * (`{ step: "model" | "" }`) and the model to start on (`"model" | ""`; left
 * as it is when not given) set, or removed when empty. Everything else the
 * task carries is kept as it is.
 */
export function applyOverrides(current, { gates = {}, models = {}, start }) {
  const next = { ...(current ?? {}) };
  const policy = { ...(next.policy ?? {}) };
  const older = { ...(next.gates ?? {}) };
  for (const [name, value] of Object.entries(gates)) {
    // `policy` wins over the older `gates`, so a change is written to one place.
    delete older[name];
    if (value) policy[name] = value;
    else delete policy[name];
  }
  const modelMap = { ...(next.models ?? {}) };
  for (const [step, value] of Object.entries(models)) {
    const model = String(value ?? "").trim();
    if (model) modelMap[step] = model;
    else delete modelMap[step];
  }
  for (const [key, value] of [["policy", policy], ["gates", older], ["models", modelMap]]) {
    if (Object.keys(value).length) next[key] = value;
    else delete next[key];
  }
  if (start !== undefined) {
    const model = String(start ?? "").trim();
    if (model) next.ladder_start = model;
    else delete next.ladder_start;
  }
  return next;
}
