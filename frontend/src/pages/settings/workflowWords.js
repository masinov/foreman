import { humanize } from "../../ui/format";
import { shortOutcome } from "./definitionWords";

// The words for a workflow's steps, routes and conditions, wherever one is
// shown or edited. Nothing here names a step of a particular workflow.

const BUILTIN = "_builtin:";
/** The step a person, or a policy, answers. */
export const GATE = "_builtin:human_gate";

export const stepLabel = (id) => humanize(id);

const isBuiltin = (role) => role.startsWith(BUILTIN);
const builtinKind = (role) => role.slice(BUILTIN.length);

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
