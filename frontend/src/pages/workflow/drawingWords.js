// A workflow's drawing in words: what each step is, what each edge says, and
// where one task or sprint went (docs/design/navigation-draft/10 and 11).

import { humanize, plural } from "../../ui/format";
import { shortOutcome } from "../settings/definitionWords";
import { SETTING_OF_GATE } from "../settings/settingsWords";
import { stepLabel, whenWords } from "../settings/workflowWords";

const BUILTIN = "_builtin:";
export const RUN_TASKS = "_builtin:run_tasks";
export const CREATE_TASKS = "_builtin:create_tasks";
export const MARK_DONE = "_builtin:mark_done";
const ROUTE = "_builtin:route";
export const MERGE = "_builtin:merge";

// The ways a step ends that take a task on, when all goes well.
const ONWARD = new Set(["done", "success", "approve", "go"]);

/**
 * Who answers a gate: `{ who, setting }`. `decidedBy` says it for each policy
 * now; where that is not known (a workflow of no project) it may be either.
 */
export function gateDecider(step, decidedBy = {}) {
  if (!step.policy) return { who: "A user", setting: null };
  return { who: decidedBy[step.policy] ?? "A user or Foreman", setting: SETTING_OF_GATE[step.policy] ?? humanize(step.policy) };
}

const DONE_BY = {
  run_tests: () => "Tests",
  command: (step) => step.command,
  human_gate: (step, decidedBy) => `${gateDecider(step, decidedBy).who}${step.policy && !decidedBy?.[step.policy] ? "" : " decides"}`,
  merge: () => "Foreman",
  route: () => "Foreman, no agent",
  mark_done: () => "",
  run_tasks: () => "The sprint's tasks",
  create_tasks: () => "Creates tasks",
  close_sprint: () => "Foreman, tag and copies",
};

/** Who or what does a step: a role, a command, Foreman, who decides a gate. */
export function stepBy(step, decidedBy = {}) {
  if (!step.role.startsWith(BUILTIN)) return humanize(step.role);
  const name = step.role.slice(BUILTIN.length);
  return DONE_BY[name]?.(step, decidedBy) ?? humanize(name);
}

/** The most characters of who does a step the drawing holds; the table under it has the whole. */
const KIND_CHARS = 26;
const short = (text) => (text.length > KIND_CHARS ? `${text.slice(0, KIND_CHARS - 1)}…` : text);

/** What one way out of a step says: its outcome, and the condition it holds under. */
export function routeLabel(role, transition) {
  const when = transition.when?.length ? `when ${whenWords(transition.when)}` : "";
  if (role === ROUTE) return when || "otherwise";
  const outcome = shortOutcome(role, transition.outcome);
  return when ? `${outcome}, ${when}` : outcome;
}

/** The ways out of a step that a drawing or a table can name: those an outcome takes. */
const routesFrom = (workflow, id) => workflow.transitions.filter((route) => route.from === id && route.outcome);

/** Every edge once, with each route it stands for: `{ from, to, routes }`. */
function edgesOf(workflow) {
  const edges = new Map();
  for (const step of workflow.steps) {
    for (const route of routesFrom(workflow, step.id)) {
      const key = `${route.from}>${route.to}`;
      if (!edges.has(key)) edges.set(key, { from: route.from, to: route.to, role: step.role, routes: [] });
      edges.get(key).routes.push(route);
    }
  }
  return edges;
}

const NOT_REACHED = { visits: 0, now: null, overrides: 0, putHere: 0, takenOff: 0, passedOver: 0 };

/**
 * Where a task or a sprint went, read from its timeline's entries and the rows
 * they make (`timelineRows`): `steps`, by step id, `{ visits, now, overrides,
 * putHere, takenOff, passedOver, why }` (`now` is the number of the visit it is
 * at); `moves`, by "from>to", `{ taken, overrides }`; `apart`, the outcomes of
 * a person's moves from no step to no step.
 *
 * Every move a person made is in one of them, so the drawing never leaves out
 * an override the Timeline shows: on its edge between two steps; `putHere` on
 * the step it led to when the task was at none (parked, then moved);
 * `takenOff` on the step it left for none (a block, a cancel); `overrides` on
 * the step it left the task at (a waiver); else `apart`.
 */
export function pathOf(rows) {
  const steps = {};
  const moves = {};
  const apart = [];
  const step = (id) => (steps[id] ??= { ...NOT_REACHED, why: [] });
  const went = (move) => {
    if (!move) return;
    const { from_step: from, to_step: to } = move;
    const byPerson = move.made_by === "override";
    if (!from || !to || from === to) {
      if (!byPerson) return;
      if (from && to) step(to).overrides += 1;
      else if (to) step(to).putHere += 1;
      else if (from) step(from).takenOff += 1;
      else apart.push(move.outcome);
      return;
    }
    const made = (moves[`${from}>${to}`] ??= { taken: 0, overrides: 0 });
    made.taken += 1;
    if (byPerson) made.overrides += 1;
  };
  for (const row of rows) {
    if (row.kind === "visit") {
      const { visit } = row;
      const seen = step(visit.step);
      seen.visits += 1;
      if (visit.open) seen.now = visit.visit;
      visit.moves.forEach(went);
      went(visit.move_out);
    } else if (row.kind === "move") {
      went(row.move);
    } else if (row.kind === "passed-over" && row.step) {
      const over = step(row.step);
      over.passedOver += 1;
      const why = whenWords(row.why.map((item) => item.condition));
      const words = row.held ? `because ${why}` : `it runs when ${why}`;
      if (!over.why.includes(words)) over.why.push(words);
    }
  }
  return { steps, moves, apart };
}

/**
 * The nodes and edges to lay out, for `workflow` with `path` (`pathOf`) over
 * it, or none. `details` says something else than who does a step
 * under its name, by step id ("12 of 13 done"); `decidedBy` is stepBy's. A person's move between two steps no
 * route joins is an edge of its own.
 */
export function drawingOf(workflow, { path = null, details = {}, decidedBy = {} } = {}) {
  const roles = Object.fromEntries(workflow.steps.map((step) => [step.id, step.role]));
  const nodes = workflow.steps.map((step) => {
    const at = path?.steps[step.id] ?? NOT_REACHED;
    return {
      id: step.id,
      title: stepLabel(step.id),
      kind: short(details[step.id] ?? stepBy(step, decidedBy)),
      end: step.role === MARK_DONE,
      over: Boolean(at.now || overWords(at)),
      ...at,
    };
  });
  const edges = edgesOf(workflow);
  for (const key of Object.keys(path?.moves ?? {})) {
    const [from, to] = key.split(">");
    if (!edges.has(key) && roles[from] && roles[to]) edges.set(key, { from, to, role: roles[from], routes: [] });
  }
  // A step's way on: its first onward route no condition chooses.
  const mainOf = {};
  for (const edge of edges.values()) {
    if (edge.routes.some((route) => ONWARD.has(route.outcome) && !route.when?.length)) mainOf[edge.from] ??= edge;
  }
  return {
    nodes,
    edges: [...edges.values()].map((edge) => {
      const plain = edge.routes.filter((route) => !route.when?.length).map((route) => routeLabel(edge.role, route));
      const chosen = edge.routes.filter((route) => route.when?.length).map((route) => routeLabel(edge.role, route));
      const made = path?.moves[`${edge.from}>${edge.to}`] ?? { taken: 0, overrides: 0 };
      return {
        from: edge.from,
        to: edge.to,
        main: mainOf[edge.from] === edge,
        forward: edge.routes.some((route) => ONWARD.has(route.outcome)),
        taken: made.taken > 0,
        // Only a person's moves went this way; else one of several did.
        override: made.overrides > 0 && made.overrides === made.taken,
        label: [
          ...(plain.length ? [{ text: plain.join(", "), condition: false }] : []),
          ...chosen.map((text) => ({ text, condition: true })),
          ...(made.overrides ? [{ text: made.overrides > 1 ? `${made.overrides} overrides` : "override", condition: true }] : []),
        ],
      };
    }),
  };
}

/** A step's caps, in words. */
export function capWords(step) {
  return [
    step.max_visits ? `at most ${plural(step.max_visits, "visit")}` : "",
    step.max_tasks ? `at most ${plural(step.max_tasks, "task")}` : "",
    step.freeze ? "freezes the files it commits" : "",
  ].filter(Boolean);
}

/** Where a step leads, one for each of its ends: `{ outcome, when, otherwise, to, carries }`. */
export function leavesOn(workflow, step) {
  const routes = routesFrom(workflow, step.id);
  return routes.map((route) => ({
    outcome: step.role === ROUTE ? "" : shortOutcome(step.role, route.outcome),
    when: route.when?.length ? whenWords(route.when) : "",
    otherwise: !route.when?.length && routes.some((other) => other.outcome === route.outcome && other.when?.length),
    to: stepLabel(route.to),
    carries: Boolean(route.carry_output),
  }));
}

/** `leavesOn`, with the ends that lead the same way in one: "denied or steered". */
export function leavesTogether(workflow, step) {
  const together = [];
  for (const { outcome, ...way } of leavesOn(workflow, step)) {
    const same = together.find((other) => ["when", "otherwise", "to", "carries"].every((key) => other[key] === way[key]));
    if (same) same.outcomes.push(outcome);
    else together.push({ ...way, outcomes: outcome ? [outcome] : [] });
  }
  return together;
}

const times = (count) => (count > 1 ? ` ${count} times` : "");

/** What stands over a step in the drawing: what a condition or a person did there, short; "" for nothing. */
export function overWords(node) {
  const byPerson = [
    node.putHere ? `put here by an override${times(node.putHere)}` : "",
    node.takenOff ? `taken off by an override${times(node.takenOff)}` : "",
    node.overrides ? `override here${times(node.overrides)}` : "",
  ].filter(Boolean);
  // Room for one of them over a step: of more, how many. The table says each.
  const said = byPerson.length > 1 ? `${node.putHere + node.takenOff + node.overrides} overrides` : byPerson[0];
  return [node.passedOver ? `passed over${times(node.passedOver)}` : "", said].filter(Boolean).join(", ");
}

/** What a path did at one step, in words, for the table and for who does not see the drawing; [] for nothing. */
export function stepPathWords(path, id) {
  const seen = path?.steps[id];
  if (!seen) return [];
  const left = Object.entries(path.moves).filter(([key, made]) => key.startsWith(`${id}>`) && made.overrides);
  return [
    seen.visits ? plural(seen.visits, "visit") : "",
    seen.putHere ? `a person's override put it here${times(seen.putHere)}` : "",
    ...left.map(([key]) => `a person's override moved it on to ${stepLabel(key.split(">")[1])}`),
    seen.takenOff ? `a person's override took it off this step${times(seen.takenOff)}` : "",
    seen.overrides ? `${plural(seen.overrides, "override")} by a person here` : "",
    seen.passedOver ? `passed over${times(seen.passedOver)}: ${seen.why.join("; ")}` : "",
  ].filter(Boolean);
}

const REQUIREMENTS = {
  tests_passed: { fact: "The tests passed" },
  code_review: { fact: "The code review approved", note: "a judgement, shown as one" },
  security_review: { fact: "The security review approved", note: "a judgement, shown as one" },
  merge_approved: { fact: "The merge was approved", note: "or the policy merge_approval" },
};

/**
 * What the merge steps require, a row for each: `{ id, fact, level, note }`.
 * A merge step that declares nothing is held to the proof its workflow's own
 * steps give (`requirements`): tests the engine ran, reviews an agent gave.
 */
export function mergeRequirements(workflow) {
  const merges = workflow.steps.filter((step) => step.role === MERGE);
  if (merges.length && merges.every((step) => !step.requires)) {
    return (workflow.requirements ?? []).map((item) => ({
      id: item.id,
      fact: item.text,
      level: item.kind === "fact" ? "engine_ran" : "agent_said",
      note: "",
    }));
  }
  const seen = new Map();
  for (const step of workflow.steps) {
    for (const item of step.requires ?? []) {
      const words = REQUIREMENTS[item.name] ?? { fact: humanize(item.name) };
      if (!seen.has(item.name)) seen.set(item.name, { id: item.name, fact: words.fact, level: item.level, note: words.note ?? "" });
    }
  }
  return [...seen.values()];
}
