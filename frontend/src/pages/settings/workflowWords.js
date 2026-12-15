import { humanize } from "../../ui/format";
import { shortOutcome } from "./definitionWords";

// The Workflow tab's rows, derived from the workflow the API returns (design
// 08). Nothing here names a step of a particular workflow: who does a step,
// how, when it moves on and where it goes otherwise come from the step's role
// and its transitions, so another definition reads differently.

const BUILTIN = "_builtin:";

export const stepLabel = (id) => humanize(id);

const isBuiltin = (role) => role.startsWith(BUILTIN);
const builtinKind = (role) => role.slice(BUILTIN.length);

const HOW_BUILTIN = {
  route: () => "chooses the next step from the task's facts; no agent runs",
  run_tests: () => "runs the project's test command",
  merge: ({ defaultBranch }) => `merges the task branch into ${defaultBranch || "the default branch"}`,
  mark_done: () => "marks the task done",
};

// What a step's outcome is called in a sentence, by what does the step.
const OUTCOMES = {
  agent: {
    done: "it reports the work done",
    approve: "it approves",
    deny: "it denies",
    steer: "it steers",
    escalate: "it escalates",
    blocked: "it is blocked",
    error: "it fails to run",
  },
  run_tests: { success: "the tests pass", failure: "the tests fail", conflict: "the branch conflicts" },
  merge: {
    success: "the merge succeeds",
    conflict: "the merge conflicts",
    failure: "the merge fails",
    updated: "the branch was out of date",
  },
  human_gate: { approve: "approved", deny: "denied", steer: "sent back" },
  default: { success: "it succeeds", failure: "it fails", done: "it is done" },
};

// A fact a route depends on (ADR-0041 section 1), as a clause: "the task
// has no criteria", "it is labelled unclear and was not planned yet".
const FACT_WORDS = {
  no_criteria: ["the task has no criteria", "the task has criteria"],
  planned: ["it was planned", "it was not planned yet"],
  frozen_touched: ["a frozen file was changed", "no frozen file was changed"],
};

export function factWords(fact) {
  const negated = fact.startsWith("not:");
  const name = negated ? fact.slice(4) : fact;
  const known = FACT_WORDS[name];
  if (known) return known[negated ? 1 : 0];
  const [kind, value = ""] = name.split(/:(.*)/s);
  const clause = {
    label: `it is labelled ${value}`,
    changed: `it changed files in ${value}`,
    changed_only: `it changed only files in ${value.split(",").join(" or ")}`,
    visits: `${value.replace(">=", " was visited ")} times or more`,
  }[kind];
  const words = clause ?? humanize(name).toLowerCase();
  return negated ? `not (${words})` : words;
}

/** The facts a route depends on, as one condition: "the task has no criteria". */
export function whenWords(when = []) {
  return when.map(factWords).join(" and ");
}

/**
 * How a route is said: its outcome, and the facts that choose it. A routing
 * step's only outcome is "go", so its routes are said by their facts alone,
 * and the one with no facts is "otherwise".
 */
export function routeWords(role, transition) {
  const facts = whenWords(transition.when);
  if (isBuiltin(role) && builtinKind(role) === "route") return facts ? `if ${facts}` : "otherwise";
  const outcome = outcomeWords(role, transition.outcome);
  return facts ? `${outcome} and ${facts}` : outcome;
}

// Compact labels for the workflow graph: short enough to read at a glance
// without clipping, while preserving the exact meaning of every fact.
const SHORT_FACT_WORDS = {
  no_criteria: ["no criteria", "has criteria"],
  planned: ["planned", "not planned"],
  frozen_touched: ["frozen file changed", "no frozen change"],
};

export function shortFactWords(fact) {
  const negated = fact.startsWith("not:");
  const name = negated ? fact.slice(4) : fact;
  const known = SHORT_FACT_WORDS[name];
  if (known) return known[negated ? 1 : 0];
  const [kind, value = ""] = name.split(/:(.*)/s);
  if (kind === "label") return negated ? `not labelled ${value}` : `labelled ${value}`;
  if (kind === "changed") return negated ? `unchanged: ${value}` : `changed: ${value}`;
  if (kind === "changed_only") {
    const list = value.split(",").join(", ");
    return negated ? `not only: ${list}` : `only: ${list}`;
  }
  if (kind === "visits") {
    const match = value.match(/^([^>]+)>=(\d+)$/);
    if (match) {
      const [, stepId, count] = match;
      return negated ? `${stepId} < ${count}` : `${stepId} ≥ ${count}`;
    }
    return negated ? `not ${value}` : value;
  }
  const words = humanize(name).toLowerCase();
  return negated ? `not ${words}` : words;
}

export function shortWhenWords(when = []) {
  return when.map(shortFactWords).join(" & ");
}

const PRIMARY_OUTCOMES = new Set(["done", "success", "approve", "go"]);

/** Compact label for a route inside the workflow graph. */
export function shortRouteWords(role, transition) {
  const facts = shortWhenWords(transition.when);
  if (isBuiltin(role) && builtinKind(role) === "route") return facts || "otherwise";
  const outcome = shortOutcome(role, transition.outcome);
  if (!facts) return outcome;
  return PRIMARY_OUTCOMES.has(transition.outcome) ? facts : `${outcome} & ${facts}`;
}

/** Fact presets offered by the workflow editor's condition dropdown. */
export const FACT_PRESETS = [
  { id: "no_criteria", label: "Task has no criteria", param: null },
  { id: "not:no_criteria", label: "Task has criteria", param: null },
  { id: "not:planned", label: "Not planned yet", param: null },
  { id: "planned", label: "Already planned", param: null },
  { id: "frozen_touched", label: "Frozen file changed", param: null },
  { id: "not:frozen_touched", label: "No frozen file changed", param: null },
  { id: "label", label: "Task has label", param: "label" },
  { id: "not:label", label: "Task does not have label", param: "label" },
  { id: "changed", label: "Changed files in", param: "group" },
  { id: "not:changed", label: "Did not change files in", param: "group" },
  { id: "changed_only", label: "Changed only files in", param: "groups" },
  { id: "visits", label: "Step visited at least", param: "visits" },
  { id: "custom", label: "Custom condition", param: "custom" },
];

const SIMPLE_PRESETS = new Set([
  "no_criteria",
  "not:no_criteria",
  "planned",
  "not:planned",
  "frozen_touched",
  "not:frozen_touched",
]);

/** Parse a fact string (e.g. "label:unclear") into editor control fields. */
export function parseFactForUi(fact = "") {
  const trimmed = fact.trim();
  if (SIMPLE_PRESETS.has(trimmed)) return { kind: trimmed, value: "", step: "", count: "2" };
  const negated = trimmed.startsWith("not:");
  const body = negated ? trimmed.slice(4) : trimmed;
  if (body.startsWith("label:")) {
    return { kind: negated ? "not:label" : "label", value: body.slice(6), step: "", count: "2" };
  }
  if (body.startsWith("changed:")) {
    return { kind: negated ? "not:changed" : "changed", value: body.slice(8), step: "", count: "2" };
  }
  if (!negated && body.startsWith("changed_only:")) {
    return { kind: "changed_only", value: body.slice(13), step: "", count: "2" };
  }
  if (!negated && body.startsWith("visits:")) {
    const match = body.slice(7).match(/^([^>]+)>=(\d+)$/);
    if (match) return { kind: "visits", value: "", step: match[1], count: match[2] };
  }
  return { kind: "custom", value: trimmed, step: "", count: "2" };
}

/** Format editor control fields back into the engine's fact grammar. */
export function formatFactFromUi({ kind, value = "", step = "", count = "2" }) {
  if (SIMPLE_PRESETS.has(kind)) return kind;
  if (kind === "label" || kind === "not:label" || kind === "changed" || kind === "not:changed" || kind === "changed_only") {
    return `${kind}:${value.trim()}`;
  }
  if (kind === "visits") {
    const n = Math.max(1, Number.parseInt(count, 10) || 1);
    return `visits:${step.trim()}>=${n}`;
  }
  return value.trim();
}

function outcomeWords(role, outcome) {
  const kind = isBuiltin(role) ? builtinKind(role) : "agent";
  return OUTCOMES[kind]?.[outcome] ?? OUTCOMES.default[outcome] ?? `its outcome is ${outcome}`;
}

function sentence(text) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// "it denies", "it steers" reads "it denies or steers": the subject is said once.
function shareSubject(items) {
  return items.every((item) => item.startsWith("it ")) ? items.map((item, i) => (i ? item.slice(3) : item)) : items;
}

function joinOr(items) {
  if (items.length <= 1) return items.join("");
  return `${items.slice(0, -1).join(", ")} or ${items[items.length - 1]}`;
}

/** Who does a step, as `{ text, quiet }`. */
function doneBy(step, rolesById, decidedBy) {
  if (!isBuiltin(step.role)) return rolesById[step.role]?.name ?? humanize(step.role);
  if (builtinKind(step.role) === "human_gate") {
    return step.policy ? (decidedBy[step.policy] ?? "A user") : "A user";
  }
  return "Foreman";
}

/** What a step's own settings say, in words: that it freezes what it commits, and how many visits it may have. */
export function stepLimits(step) {
  return [
    step.freeze ? "Freezes the files it commits" : null,
    step.max_visits != null ? `At most ${step.max_visits} ${step.max_visits === 1 ? "visit" : "visits"}` : null,
  ].filter(Boolean);
}

/** How a step is done, as `{ text, model }`. */
function how(step, rolesById, { defaultBranch }) {
  if (!isBuiltin(step.role)) {
    const role = rolesById[step.role];
    const ladder = role?.model_ladder?.length ? role.model_ladder.join(" → ") : null;
    return { text: "agent, ", model: ladder || role?.model || null, fallback: "project default model" };
  }
  const kind = builtinKind(step.role);
  if (kind === "human_gate") {
    return { text: step.policy ? "this project's Who decides setting" : "always waits for a user" };
  }
  const describe = HOW_BUILTIN[kind];
  return { text: describe ? describe({ defaultBranch }) : "a built-in step" };
}

/**
 * The rows of the steps table. `decidedBy` maps a gate's policy (`merge_approval`)
 * to who decides it now, as the page's words ("A person" or "Foreman").
 *
 * A transition to a later step is how a step moves on; one to the same or an
 * earlier step is where it goes otherwise.
 */
export function stepRows(workflow, { decidedBy = {}, defaultBranch = "" } = {}) {
  const rolesById = Object.fromEntries(workflow.roles.map((role) => [role.id, role]));
  const order = workflow.steps.map((step) => step.id);
  return workflow.steps.map((step, index) => {
    const outgoing = workflow.transitions.filter((t) => t.from === step.id && t.outcome);
    const forward = outgoing.filter((t) => order.indexOf(t.to) > index);
    const back = outgoing.filter((t) => order.indexOf(t.to) <= index);

    const next = order[index + 1];
    // Routes chosen by facts are said one by one, each with its step: they
    // cannot be joined into "it approves or it steers".
    const chosen = forward.some((t) => (t.when ?? []).length) || isBuiltin(step.role) && builtinKind(step.role) === "route";
    const movesOn = !forward.length
      ? null
      : chosen
        ? forward.map((t) => `${sentence(routeWords(step.role, t))}: ${stepLabel(t.to)}`).join("; ")
        : joinOr(shareSubject(forward.map((t) => outcomeWords(step.role, t.outcome)))) +
          (forward.some((t) => t.to !== next) ? ` (goes to ${joinOr([...new Set(forward.map((t) => stepLabel(t.to)))])})` : "");

    const byTarget = new Map();
    for (const transition of back) {
      const key = `${transition.to}:${transition.carry_output}`;
      const entry = byTarget.get(key) ?? { to: transition.to, carry: transition.carry_output, outcomes: [] };
      entry.outcomes.push(routeWords(step.role, transition));
      byTarget.set(key, entry);
    }
    const otherwise = [...byTarget.values()].map(
      (entry) =>
        `${sentence(`if ${joinOr(shareSubject(entry.outcomes))}`)}: back to ${stepLabel(entry.to)}${entry.carry ? ", with its output" : ""}`,
    );

    return {
      id: step.id,
      label: stepLabel(step.id),
      doneBy: doneBy(step, rolesById, decidedBy),
      how: how(step, rolesById, { defaultBranch }),
      limits: stepLimits(step),
      movesOn,
      final: outgoing.length === 0,
      otherwise,
    };
  });
}

/** Where a requirement comes from, by its kind (ADR-0018). */
export const REQUIREMENT_SOURCES = {
  fact: { kind: "Fact", source: "measured by the engine" },
  claim: { kind: "Claim", source: "reported by the reviewing agent" },
};
