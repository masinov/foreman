// A task's timeline in words. Everything here is read from the record
// (`GET /tasks/{id}/timeline`); what the record does not hold is said to be
// missing and never worked out from something else.

import { formatDayTime, humanize, plural, shortSha } from "../../ui/format";
import { BACKEND_NAMES } from "../settings/definitionWords";
import { FOREMAN, ORCHESTRATOR, outcomeTone, outcomeWord, testResultWords, userName } from "../shared/activityWords";

/** Who established a fact, in two words (navigation question 30). */
export const LEVEL_WORDS = {
  engine_ran: "Engine ran",
  engine_saw: "Engine saw",
  worker_said: "Worker said",
  agent_said: "Agent said",
  person_said: "Person said",
};

export const LEGEND = [
  ["engine_ran", "the engine ran it and read the result"],
  ["engine_saw", "seen in the agent's session"],
  ["agent_said", "an agent's statement or judgement"],
  ["person_said", "a named person"],
];

const BUILTIN = "_builtin:";

const ORDINALS = ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth"];

/** "second time": which visit of its step one is, or "" for the first. */
export function timeWords(visit) {
  if (!(visit > 1)) return "";
  return ORDINALS[visit - 1] ? `${ORDINALS[visit - 1]} time` : `visit ${visit}`;
}

/** A visit by its step's name and which time it is: "Test", "Test, second time". */
export function visitName({ step, visit }) {
  return [humanize(step), timeWords(visit)].filter(Boolean).join(", ");
}

/**
 * The task's runs that no visit holds. `ran` is false when the record holds
 * only the filing and Foreman's own records about the task (a document it rests
 * on changed, say): those are not steps, so the task has not started.
 */
export function runsApart({ entries, runs_apart: runs = [] }) {
  const listed = runs.filter((run) => run.as !== "filing");
  return {
    filed: runs.find((run) => run.as === "filing") ?? null,
    listed,
    ran: entries.length > 0 || listed.some((run) => run.role_id !== ORCHESTRATOR),
  };
}

/** What those runs are, saying only what the record shows of them. */
export function runsApartWords(timeline) {
  const { listed, ran } = runsApart(timeline);
  if (!listed.length) return "";
  if (!ran) return `Foreman made ${plural(listed.length, "record")} about this task.`;
  if (!timeline.entries.length) return `${plural(listed.length, "run")} of this task ${listed.length === 1 ? "is" : "are"} on record.`;
  const before = listed.filter((run) => run.as === "before_ledger").length;
  const other = listed.length - before;
  return [
    before ? `${plural(before, "run")} of this task started before its first record.` : "",
    other ? `${plural(other, "run")} ${other === 1 ? "belongs" : "belong"} to no visit.` : "",
  ]
    .filter(Boolean)
    .join(" ");
}

/** What a built-in step does, where there is no agent to name: Foreman runs it. */
const BUILTIN_WORDS = {
  run_tests: "the project's tests",
  command: "a command",
  human_gate: "a gate",
  merge: "the merge",
  mark_done: "closes the task",
  run_tasks: "the sprint's tasks",
  create_tasks: "creates tasks",
  close_sprint: "closes the sprint",
};

const foremanRan = (builtin) => `${FOREMAN}, ${BUILTIN_WORDS[builtin] ?? humanize(builtin).toLowerCase()}`;

const builtinOf = (role) => (String(role ?? "").startsWith(BUILTIN) ? role.slice(BUILTIN.length) : null);

// Facts only a built-in step writes: they say what a step was once pruning
// removed the run that named its role.
const BUILTIN_FACTS = {
  "tests.result": "run_tests",
  "command.result": "command",
  "gate.decision": "human_gate",
  "merge.guard": "merge",
  "merge.landed": "merge",
};

function factBuiltin(visit) {
  const fact = [...visit.engine, ...visit.said].find((item) => BUILTIN_FACTS[item.name]);
  return fact ? BUILTIN_FACTS[fact.name] : null;
}

const same = (list) => [...new Set(list.filter(Boolean))];

/** Whether every run of a visit was a built-in step's: it has no agent, so nothing said is not a gap. */
export function hasNoAgent(visit) {
  if (builtinOf(visit.role)) return true;
  if (!visit.runs.length) return false;
  return visit.runs.every((run) => (run.role_id ? builtinOf(run.role_id) : factBuiltin(visit)));
}

/** The worker a visit's facts name: where its command ran. */
function workerOf(visit) {
  return same(visit.engine.map((fact) => fact.value?.worker))[0] ?? null;
}

/**
 * Who ran a visit, in words: the role and the program it ran in, or what the
 * built-in step is. A run pruning removed no longer says who it was; what an
 * agent said in it still names the role.
 */
export function whoRan(visit) {
  const words = same(
    visit.runs.map((run) => {
      if (!run.role_id) return null;
      const builtin = builtinOf(run.role_id);
      if (builtin) return foremanRan(builtin);
      return [humanize(run.role_id), BACKEND_NAMES[run.backend] ?? run.backend].filter(Boolean).join(", ");
    }),
  );
  const worker = workerOf(visit);
  if (words.length) return [words.join("; then "), worker ? `on ${worker}` : ""].filter(Boolean).join(", ");
  const builtin = factBuiltin(visit);
  if (builtin) return [foremanRan(builtin), worker ? `on ${worker}` : ""].filter(Boolean).join(", ");
  // A sprint's step may have no run of its own: what it is comes from its workflow.
  const step = builtinOf(visit.role);
  if (step) return foremanRan(step);
  const said = same(visit.said.filter((fact) => fact.level === "agent_said").map((fact) => fact.actor));
  if (said.length) return said.map(humanize).join(", then ");
  return visit.runs.length ? "Who ran it is not on record" : "No run on record";
}

/** "10:31" on the day `since` is of, else with its day. */
function until(at, since) {
  const [day, time] = [formatDayTime(at), formatDayTime(since)];
  const cut = day.lastIndexOf(", ");
  return time && day.slice(0, cut) === time.slice(0, time.lastIndexOf(", ")) ? day.slice(cut + 2) : day;
}

/** When a visit ran: "11 Nov, 10:02 to 10:31", and which end of it is not on record. */
export function whenRan(visit) {
  const start = formatDayTime(visit.started_at);
  const pruned = visit.start_read_from === "ledger" && visit.runs.some((run) => run.id && run.kept?.run === false);
  // Its run is gone: the first thing the ledger holds of it is not its start.
  const from = !start ? "Start not on record" : pruned ? `First record ${start}` : start;
  // Over within the minute (a gate a policy answered): one time says it.
  if (visit.ended_at && start === formatDayTime(visit.ended_at)) return from;
  if (visit.ended_at) return start ? `${from} to ${until(visit.ended_at, visit.started_at)}` : `${from}, left ${formatDayTime(visit.ended_at)}`;
  return visit.open ? `${from}, not ended` : `${from}, end not on record`;
}

/** What a visit's runs cost together, or null when no run on record says a cost. */
export function visitCost(visit) {
  const costs = visit.runs.map((run) => run.cost_usd).filter((cost) => cost !== null && cost !== undefined);
  return costs.length ? costs.reduce((sum, cost) => sum + Number(cost), 0) : null;
}

/** What pruning removed of a visit's runs, in a sentence, or "". */
export function notKept(visit) {
  const named = visit.runs.filter((run) => run.id && run.kept);
  const gone = named.filter((run) => run.kept.run === false).length;
  if (gone) {
    return gone === visit.runs.length
      ? `${gone === 1 ? "Its run is" : "Its runs are"} no longer kept: the prompt, the transcript and the cost are gone.`
      : `${gone} of its ${visit.runs.length} runs are no longer kept.`;
  }
  const lost = [
    named.some((run) => run.kept.prompt === false) ? "prompt" : "",
    named.some((run) => run.kept.events === false) ? "transcript" : "",
  ].filter(Boolean);
  return lost.length ? `Its ${lost.join(" and its ")} ${lost.length > 1 ? "are" : "is"} no longer kept.` : "";
}

/** A step as the page names it; none is "no step". */
export function stepWord(step) {
  return step ? humanize(step) : "no step";
}

/**
 * What a step's outcome says, as a person says it: "Passed", "Approved",
 * "Sent back". A step that only succeeded says what that is for what it does.
 */
export function moveWord(move, visit = null) {
  const outcome = String(move.outcome ?? "").toLowerCase();
  if (outcome === "start") return "Started";
  if (outcome !== "success") return outcomeWord(outcome);
  const builtin = visit ? (builtinOf(visit.role) ?? builtinOf(visit.runs.find((run) => run.role_id)?.role_id) ?? factBuiltin(visit)) : null;
  return { run_tests: "Passed", merge: "Merged", mark_done: "Closed", close_sprint: "Closed" }[builtin] ?? "Done";
}

/** What a person did by an override, as done: "Unblocked". */
const OVERRIDES = { move: "Moved", block: "Blocked", unblock: "Unblocked", cancel: "Cancelled", reopen: "Reopened", complete: "Closed" };
export const overrideWord = (outcome) => OVERRIDES[outcome] ?? humanize(outcome);

/** Where a move went, after "then". */
export function whereTo(move, { ended = false } = {}) {
  if (!move.to_step) return ended ? "the end" : "no step";
  return move.to_step === move.from_step ? `${humanize(move.to_step)} again` : humanize(move.to_step);
}

/** A person as a record names them: their login, or "a person" when only the channel was kept. */
export function personWord(actor) {
  const name = userName(actor);
  return name === "a user" ? "a person who is not named" : name;
}

// The records a move can name as what its outcome was read from
// (foreman/domain/outcome_facts.py): facts, and moves where a move is what counted.
const RECORD_WORDS = {
  "merge.landed": "the merge",
  "merge.guard": "the check of what the merge requires",
  "gate.decision": "the decision at the gate",
  "review.verdict": "the review’s verdict",
  "review.command": "a command the review ran",
  "tests.result": "the tests’ result",
  "tests.plan_checks": "whether the plan’s checks passed",
  "tests.plan_checks_before": "whether the plan’s checks failed before the work",
  "command.result": "the command’s result",
  "report.claims": "the agent’s report",
  "tasks.created": "the tasks it created",
};

export function recordWords(item) {
  if (item.kind === "move") return item.level === "policy" ? "a setting’s approval" : "a person’s override";
  return RECORD_WORDS[item.name] ?? humanize(item.name.replace(/\./g, " ")).toLowerCase();
}

/** Who established a record a move names. */
export function recordActor(item) {
  if (!item.actor) return "somebody not on record";
  if (item.level === "person_said" || item.level === "override") return personWord(item.actor);
  if (item.level === "policy") return item.actor;
  return item.actor === "foreman" || builtinOf(item.actor) ? "Foreman" : humanize(item.actor);
}

/** The records a move names, one line for those that read alike (a review's commands), or null when it says of none. */
export function restedOnLines(move) {
  if (!move.rested_on) return null;
  return seenOnce(move.rested_on, (item) => (item.on_record ? { ...item, id: null, at: null } : item.id));
}

/** A person's reason for a move; one that is only the action's name gives none. */
export function moveReason(move) {
  const reason = String(move.reason ?? "").trim();
  return reason && reason !== move.outcome ? reason : "";
}

/** Whether a person's move replaces what a step's outcome chose, so that its record says where that led. */
export function replacesOutcome(move) {
  return move.outcome === "move" || move.outcome === "waive" || move.passed_over.length > 0;
}

// The merge guard's checks and requirements (foreman/domain/merge_checks.py,
// merge_requirements.py), as short as a row needs.
const CHECK_WORDS = {
  frozen_files_touched: "frozen files unchanged",
  tests_not_required: "the workflow requires passed tests to merge",
  no_code_delta: "the branch changes files",
  docs_only_impl_task: "the change is not only documentation or tests",
  missing_acceptance_criteria: "the task has acceptance criteria",
  tests_not_run: "the tests have run",
  tests_passed: "tests passed",
  proof: "the rest of the proof (tests and review of this commit)",
  code_review: "code review approved",
  security_review: "security review approved",
  merge_approved: "merge approved",
};

export function checkWords(name) {
  return CHECK_WORDS[name] ?? humanize(name).toLowerCase();
}

/** How a command ended: "exit 1", "timed out", or that no exit was read. */
export function exitWords(value) {
  if (value.timed_out) return "timed out";
  if (value.exit_code === null || value.exit_code === undefined) return "no exit status on record";
  return `exit ${value.exit_code}`;
}

/** The items grouped by what `keyOf` says of each, in the order each group was first seen. */
export function seenOnce(items, keyOf) {
  const groups = new Map();
  for (const item of items) {
    const key = JSON.stringify(keyOf(item));
    groups.set(key, [...(groups.get(key) ?? []), item]);
  }
  return [...groups.values()];
}

/** "3 times": how often a command was seen with the same end. */
export function againWords(times) {
  return `${times} times`;
}

const COMMAND_FACTS = new Set(["tests.result", "command.result", "review.command"]);

/**
 * A visit's facts as lines, each a list of facts. The same command that ended
 * the same way is one line; one that differs in anything its line says (who
 * established it, its exit, its commit, what it counted) is a line of its own.
 */
export function factLines(facts) {
  return seenOnce(facts, (fact) => {
    if (!COMMAND_FACTS.has(fact.name)) return [fact.id];
    const { command, uncommitted } = fact.value;
    return [fact.name, fact.level, command, exitWords(fact.value), fact.subject?.commit ?? null, countWords(fact.value), Boolean(uncommitted)];
  });
}

/** What a test command counted, where its report was read: "2 of 1,412 tests failed". */
export function countWords(value) {
  return testResultWords(value.counts);
}

/** 1, 2, 3, 5 -> "1 to 3 and 5". */
export function numberWords(numbers) {
  const spans = [];
  for (const number of numbers) {
    const last = spans[spans.length - 1];
    if (last && last[1] === number - 1) last[1] = number;
    else spans.push([number, number]);
  }
  const words = spans.flatMap(([from, to]) => (from === to ? [`${from}`] : to === from + 1 ? [`${from}`, `${to}`] : [`${from} to ${to}`]));
  return words.length > 1 ? `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}` : (words[0] ?? "");
}

/** The criteria by what was said of them: "criteria 1 to 3 verified", "criterion 4 judgement". */
export function criteriaWords(criteria, wordOf) {
  const groups = new Map();
  criteria.forEach((item, index) => {
    const word = wordOf(item);
    groups.set(word, [...(groups.get(word) ?? []), index + 1]);
  });
  return [...groups].map(([word, numbers]) => `${numbers.length === 1 ? "criterion" : "criteria"} ${numberWords(numbers)} ${word}`).join("; ");
}

/**
 * Several commands in one line, by how they ended: "9 commands the review ran,
 * all passed", "5 commands the review ran: 4 passed, 1 did not". `ends` is
 * true, false or null (not on record) for each.
 */
export function commandsWords(what, ends) {
  const count = (end) => ends.filter((item) => item === end).length;
  const [passed, failed, unknown] = [count(true), count(false), count(null)];
  const said = `${plural(ends.length, "command")} ${what}`;
  if (passed === ends.length) return `${said}, all passed`;
  const parts = [passed ? `${passed} passed` : "", failed ? `${failed} did not` : "", unknown ? `${unknown} with no result on record` : ""];
  return `${said}: ${parts.filter(Boolean).join(", ")}`;
}

/** What the engine saw of a test a review says it ran. */
export function checkedWords(check) {
  const saw = check.engine_saw;
  if (!saw) return "the engine did not see it run";
  if (saw.exit_code === null || saw.exit_code === undefined) return "the engine saw it run, with no exit status on record";
  return `the engine saw exit ${saw.exit_code}${check.check === "contradicted" ? ", which contradicts it" : ""}`;
}

/** What a hand-over's part is, by the name the engine gives it (foreman/engine/prompts.py). */
const PART_WORDS = {
  template: "Role",
  notes: "Notes",
  notes_told_to_the_working_role: "Notes the working role was told",
  previous_feedback: "Carried feedback",
  previous_output: "The last step's output",
  developer_report: "The developer's report",
  task_documents: "Documents the task rests on",
  repo_instructions: "Repository instructions",
};

export function partWords(part) {
  const role = part.name === "template" ? part.records?.find((record) => record.kind === "role") : null;
  const word = PART_WORDS[part.name] ?? humanize(part.name);
  return role ? `${word}: ${humanize(role.id).toLowerCase()}` : word;
}

/** How a part compares with the step's hand-over before it. */
export function changeWords(part, given) {
  if (part.change === "changed") return `Changed since visit ${given.compared_with_visit}`;
  if (part.change === "added") return `Not given at visit ${given.compared_with_visit}`;
  return "";
}

/** A digest as a row shows it. */
export function digestWords(digest) {
  return digest ? `sha256:${String(digest).slice(0, 6)}…` : "not on record";
}

/** Whether a note was kept or only reported when a step was given it, and what a person did since. */
export function noteWords(note, givenAt) {
  const written = note.written_by?.kind === "person";
  const kept = written || (note.kept_at && givenAt && new Date(note.kept_at) <= new Date(givenAt));
  if (kept) return { kept: true, word: "kept", since: note.state === "kept" ? "" : `now ${note.state_words ?? note.state}` };
  return { kept: false, word: "reported", since: note.state === "reported" ? "" : `now ${note.state_words ?? note.state}` };
}

/** A value with no words of its own, field by field, so nothing recorded is hidden. */
export function valueWords(value) {
  const short = (item) => {
    const text = typeof item === "string" ? item : JSON.stringify(item);
    return text && text.length > 100 ? `${text.slice(0, 100)}…` : String(text);
  };
  if (value === null || typeof value !== "object") return short(value);
  if (Array.isArray(value)) return `${plural(value.length, "item")}: ${value.map(short).join(", ")}`;
  return Object.entries(value).map(([key, item]) => `${humanize(key).toLowerCase()} ${short(item)}`).join(", ");
}

/** The tone of an outcome that is over: only a failure has a colour, since amber is for what needs a person now. */
export function pastTone(outcome) {
  return outcomeTone(outcome) === "failed" ? "failed" : "";
}

/** "Read at 77b2d10", or that the record holds no commit. */
export function commitWord(sha) {
  return shortSha(sha) || "not on record";
}

function passedOver(move, key) {
  const conditions = move?.conditions;
  if (!conditions) return [];
  const rows = [];
  const add = (step, why, held) => rows.push({ kind: "passed-over", key: `${key}:over:${rows.length}`, step, why, held, move });
  // A condition chose another route: the default's step was passed over.
  if (conditions.passed_over_step) add(conditions.passed_over_step.step, conditions.passed_over_step.why, true);
  const routes = conditions.not_taken ?? [];
  for (const route of routes) add(route.step, route.why, false);
  // A condition did not hold, and the workflow as it was then is not there to say where it led.
  if (conditions.default_taken && !routes.length && conditions.not_held.length) add(undefined, conditions.not_held, false);
  return rows;
}

/**
 * The timeline's rows, in order. A visit has its number in the task; a step a
 * condition passed over is a row of its own after the visit it was passed
 * over from, with no number, since it did not run. Each row has a `key` that
 * stays its own when the timeline is read again.
 */
export function timelineRows(entries) {
  const rows = [];
  const seen = new Map();
  let number = 0;
  for (const entry of entries) {
    if (entry.kind === "visit") {
      number += 1;
      // Before visits were numbered apart, two of a step may share a number.
      const name = `${entry.step}:${entry.visit}`;
      seen.set(name, (seen.get(name) ?? 0) + 1);
      const key = `${name}:${seen.get(name)}`;
      rows.push({ kind: "visit", key, number, visit: entry }, ...passedOver(entry.move_out, key));
    } else if (entry.kind === "move") {
      rows.push({ kind: "move", key: entry.id, move: entry }, ...passedOver(entry, entry.id));
    } else if (entry.kind === "block") {
      rows.push({ kind: "block", key: `block:${entry.at}`, block: entry });
    } else {
      rows.push({ kind: "fact", key: entry.id, fact: entry });
    }
  }
  return rows;
}

/** A person's moves among some rows, so that folding them away does not hide that there were any. */
export function overridesIn(rows) {
  const moves = rows.flatMap((row) => (row.kind === "visit" ? [...row.visit.moves, row.visit.move_out] : row.kind === "move" ? [row.move] : []));
  return moves.filter((move) => move?.made_by === "override").length;
}
