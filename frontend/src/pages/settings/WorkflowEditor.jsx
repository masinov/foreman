import React, { useEffect, useId, useRef, useState } from "react";

import { Button } from "../../ui/Button";
import { Field } from "../../ui/Field";
import { humanize } from "../../ui/format";
import { Mono } from "../../ui/Mono";
import { DefinitionDialog } from "./DefinitionDialog";
import { GATE_POLICY, idFromName, outcomeWords } from "./definitionWords";
import { WorkflowGraph } from "./WorkflowGraph";
import { FACT_PRESETS, formatFactFromUi, parseFactForUi, shortRouteWords } from "./workflowWords";

const COMMAND = "_builtin:command";
const GATE = "_builtin:human_gate";
const LAST = "_builtin:mark_done";
const ROUTE = "_builtin:route";

const MISSING_COMMAND_MESSAGE = "Enter the command this step runs.";
const INVALID_TIMEOUT_MESSAGE = "Enter a whole number of seconds, or 0 for no limit.";
const STEP_FIELD_RE = /^steps\.([^.]+)\.(command|timeout_seconds)$/;

// Where a way of ending leads, besides another step (held by that step's key).
const NEXT = "_next"; // the step below, or the end after the last step
const STOP = ""; // nowhere: the task stops and waits for a user
const END = "_end"; // straight to the end (only kept if a workflow already says so)

const PRESET_BY_ID = Object.fromEntries(FACT_PRESETS.map((preset) => [preset.id, preset]));

/** Build destination `<option>` items for a step route or fallback dropdown. */
function targetOptions({ steps, index, stepKey, below, hasEnd, allowNext, chosen }) {
  const options = [];
  if (allowNext) {
    options.push({
      value: NEXT,
      label: below
        ? `on to ${index + 2} · ${below.title}`
        : hasEnd
          ? "the task is done"
          : "stop and wait for a user",
    });
  }
  steps.forEach((entry, other) => {
    if (entry.key === stepKey) return;
    if (allowNext && below && entry.key === below.key) return;
    const prefix = other < index ? "back to" : other === index + 1 ? "on to" : "ahead to";
    options.push({ value: entry.key, label: `${prefix} ${other + 1} · ${entry.title}` });
  });
  if (hasEnd && (!allowNext || Boolean(below) || chosen === END)) {
    options.push({ value: END, label: "the task is done" });
  }
  options.push({ value: STOP, label: "stop and wait for a user" });
  return options;
}

/** Validate a single fact string before saving; return an error message or null. */
function factError(fact, stepTitle) {
  const parsed = parseFactForUi(fact);
  if (parsed.kind === "label" || parsed.kind === "not:label") {
    if (!parsed.value.trim()) return `${stepTitle}: enter a label name for the condition.`;
  } else if (parsed.kind === "changed" || parsed.kind === "not:changed" || parsed.kind === "changed_only") {
    if (!parsed.value.trim()) return `${stepTitle}: enter a path group for the condition.`;
  } else if (parsed.kind === "visits") {
    if (!parsed.step.trim()) return `${stepTitle}: choose a step for the visit count condition.`;
  } else if (parsed.kind === "custom") {
    if (!parsed.value.trim()) return `${stepTitle}: enter a condition or remove the empty row.`;
  }
  return null;
}

/**
 * One workflow, as a sequence. A task enters at the first step and leaves
 * after the last, done. Each step has a name, who does it, optional
 * conditional routes chosen by the task's facts (ADR-0041), and a default
 * destination for each way the step can end.
 *
 * Steps are held by a key of their own, so renaming a step keeps what points
 * at it; the ids are made from the names when the form is saved.
 */
export function WorkflowEditor({ open, projectId, workflow, isNew = false, vocabulary, existingIds = [], onClose, onSaved }) {
  const [name, setName] = useState("");
  const [steps, setSteps] = useState([]);
  // Whether the workflow ends with the one step that marks a task done, which
  // the form then keeps out of sight as "the end".
  const [hasEnd, setHasEnd] = useState(true);
  const [initialSnapshot, setInitialSnapshot] = useState("");
  const nextKey = useRef(0);
  const nextRule = useRef(0);
  const whoId = useId();
  const labelsListId = useId();
  const groupsListId = useId();
  // The step shown beside the graph, by its key.
  const [selected, setSelected] = useState(null);
  // Field-level errors on a step, keyed by step key then field name.
  const [fieldErrors, setFieldErrors] = useState({});

  const doneBy = (role) => vocabulary?.done_by.find((entry) => entry.role === role);
  const outcomesOf = (role) => (role === LAST ? [] : (doneBy(role)?.outcomes ?? []));
  // A step that may change the code: an agent that ends by saying it is done.
  const works = (role) => !role.startsWith("_builtin:") && outcomesOf(role).join() === "done";

  useEffect(() => {
    if (!open || !workflow) return;
    const initName = isNew ? "" : workflow.name;
    setName(initName);
    const all = workflow.steps;
    const ends = all.filter((step) => step.role === LAST);
    const closing = ends.length === 1 && all[all.length - 1].role === LAST && all.length > 1 ? all[all.length - 1] : null;
    const shown = closing ? all.slice(0, -1) : all;
    const keys = Object.fromEntries(shown.map((step, index) => [step.id, `k${index}`]));
    nextKey.current = shown.length;
    let ruleCounter = 0;
    setHasEnd(Boolean(closing));
    setSelected(shown.length ? keys[shown[0].id] : null);
    setFieldErrors({});

    const initSteps = shown.map((step, index) => {
      const below = shown[index + 1]?.id ?? closing?.id;
      const outcomesList =
        step.role === LAST ? [] : (vocabulary.done_by.find((entry) => entry.role === step.role)?.outcomes ?? []);
      const rawRoutes = Array.isArray(step.routes) && step.routes.length
        ? step.routes
        : Object.entries(step.then ?? {}).map(([outcome, target]) => ({
            outcome,
            to: target?.to ?? "",
            when: [],
            carry_output: Boolean(target?.carry_output),
          }));

      const outcomes = {};
      outcomesList.forEach((outcome, at) => {
        const matching = rawRoutes.filter((route) => route.outcome === outcome);
        const condRoutes = matching.filter((route) => (route.when ?? []).length > 0);
        const defaultRoute = [...matching].reverse().find((route) => !(route.when ?? []).length) ?? null;

        const rules = condRoutes.map((route) => {
          let to = STOP;
          if (closing && route.to === closing.id) to = END;
          else if (route.to && keys[route.to]) to = keys[route.to];
          return {
            id: `r${ruleCounter++}`,
            when: [...(route.when ?? [])],
            to,
            carry_output: Boolean(route.carry_output),
          };
        });

        let fallbackTo = STOP;
        if (defaultRoute?.to) {
          if (at === 0 && step.role !== ROUTE && defaultRoute.to === below) fallbackTo = NEXT;
          else if (closing && defaultRoute.to === closing.id) fallbackTo = END;
          else fallbackTo = keys[defaultRoute.to] ?? STOP;
        }
        outcomes[outcome] = {
          rules,
          fallback: {
            to: fallbackTo,
            carry_output: defaultRoute ? Boolean(defaultRoute.carry_output) : null,
          },
        };
      });

      return {
        key: keys[step.id],
        originalId: step.id,
        label: humanize(step.id),
        role: step.role,
        policy: step.policy ?? "",
        command: step.command ?? "",
        timeoutSeconds: step.timeout_seconds !== null && step.timeout_seconds !== undefined ? String(step.timeout_seconds) : "",
        freeze: Boolean(step.freeze),
        maxVisits: step.max_visits ?? null,
        outcomes,
      };
    });
    setSteps(initSteps);
    setInitialSnapshot(JSON.stringify({ name: initName, steps: initSteps }));
    nextRule.current = ruleCounter;
    // Only a different workflow starts the form over.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, workflow?.id, isNew]);

  if (!workflow) return null;
  const dirty = Boolean(initialSnapshot) && JSON.stringify({ name, steps }) !== initialSnapshot;

  /** Default outcomes for a step put at `index`: on, and otherwise back to the work. */
  function defaultOutcomes(role, index, list) {
    const earlier = list.slice(0, index).filter((entry) => works(entry.role));
    const back = earlier.length ? earlier[earlier.length - 1].key : STOP;
    return Object.fromEntries(
      outcomesOf(role).map((outcome, at) => [
        outcome,
        { rules: [], fallback: { to: at === 0 ? NEXT : back, carry_output: null } },
      ]),
    );
  }

  const change = (key, patch) => setSteps((prev) => prev.map((step) => (step.key === key ? { ...step, ...patch } : step)));

  function clearStepError(stepKey, fieldName = null) {
    setFieldErrors((prev) => {
      const current = prev[stepKey];
      if (!current) return prev;
      if (!fieldName) {
        const next = { ...prev };
        delete next[stepKey];
        return next;
      }
      if (!(fieldName in current)) return prev;
      const updated = { ...current };
      delete updated[fieldName];
      const next = { ...prev };
      if (Object.keys(updated).length) next[stepKey] = updated;
      else delete next[stepKey];
      return next;
    });
  }

  function updateOutcome(stepKey, outcome, updater) {
    setSteps((prev) =>
      prev.map((step) => {
        if (step.key !== stepKey) return step;
        const current = step.outcomes[outcome] ?? { rules: [], fallback: { to: STOP, carry_output: null } };
        return { ...step, outcomes: { ...step.outcomes, [outcome]: updater(current) } };
      }),
    );
  }

  function changeRole(step, index, role) {
    const fresh = defaultOutcomes(role, index, steps);
    // A way of ending the new doer shares with the old keeps where it led.
    const outcomes = Object.fromEntries(
      Object.entries(fresh).map(([outcome, fallbackState]) => [outcome, step.outcomes[outcome] ?? fallbackState]),
    );
    clearStepError(step.key);
    change(step.key, {
      role,
      policy: role === GATE ? step.policy : "",
      command: role === COMMAND ? step.command : "",
      timeoutSeconds: role === COMMAND ? step.timeoutSeconds : "",
      outcomes,
      maxVisits: role === GATE ? null : step.maxVisits,
    });
  }

  function move(index, by) {
    const next = [...steps];
    const [taken] = next.splice(index, 1);
    next.splice(index + by, 0, taken);
    setSteps(next);
  }

  function add() {
    const key = `k${nextKey.current++}`;
    const first = vocabulary.done_by.find((entry) => !entry.role.startsWith("_builtin:")) ?? vocabulary.done_by[0];
    setSteps([
      ...steps,
      {
        key,
        originalId: null,
        label: "",
        role: first.role,
        policy: "",
        command: "",
        timeoutSeconds: "",
        freeze: false,
        maxVisits: null,
        outcomes: defaultOutcomes(first.role, steps.length, steps),
      },
    ]);
    setSelected(key);
  }

  function remove(key) {
    const remaining = steps
      .filter((step) => step.key !== key)
      .map((step) => ({
        ...step,
        outcomes: Object.fromEntries(
          Object.entries(step.outcomes).map(([outcome, state]) => [
            outcome,
            {
              rules: state.rules.map((rule) => (rule.to === key ? { ...rule, to: STOP } : rule)),
              fallback: state.fallback.to === key ? { ...state.fallback, to: STOP } : state.fallback,
            },
          ]),
        ),
      }));
    setSteps(remaining);
    clearStepError(key);
    if (selected === key) {
      const oldIndex = steps.findIndex((step) => step.key === key);
      const nextStep = remaining[Math.min(oldIndex, remaining.length - 1)];
      setSelected(nextStep?.key ?? null);
    }
  }

  function addRule(stepKey, outcome, index) {
    const defaultFact = steps[index]?.role === ROUTE ? "no_criteria" : "frozen_touched";
    const defaultTarget = steps[index + 1]?.key ?? steps[0]?.key ?? (hasEnd ? END : STOP);
    const id = `r${nextRule.current++}`;
    updateOutcome(stepKey, outcome, (state) => ({
      ...state,
      rules: [...state.rules, { id, when: [defaultFact], to: defaultTarget === stepKey ? STOP : defaultTarget, carry_output: false }],
    }));
  }

  function updateRule(stepKey, outcome, ruleId, patch) {
    updateOutcome(stepKey, outcome, (state) => ({
      ...state,
      rules: state.rules.map((rule) => (rule.id === ruleId ? { ...rule, ...patch } : rule)),
    }));
  }

  function removeRule(stepKey, outcome, ruleId) {
    updateOutcome(stepKey, outcome, (state) => ({
      ...state,
      rules: state.rules.filter((rule) => rule.id !== ruleId),
    }));
  }

  function moveRule(stepKey, outcome, ruleIndex, by) {
    updateOutcome(stepKey, outcome, (state) => {
      const next = [...state.rules];
      const [taken] = next.splice(ruleIndex, 1);
      next.splice(ruleIndex + by, 0, taken);
      return { ...state, rules: next };
    });
  }

  function updateFact(stepKey, outcome, ruleId, factIndex, nextFact) {
    updateOutcome(stepKey, outcome, (state) => ({
      ...state,
      rules: state.rules.map((rule) => {
        if (rule.id !== ruleId) return rule;
        const when = [...rule.when];
        when[factIndex] = nextFact;
        return { ...rule, when };
      }),
    }));
  }

  function addFact(stepKey, outcome, ruleId) {
    updateOutcome(stepKey, outcome, (state) => ({
      ...state,
      rules: state.rules.map((rule) => (rule.id === ruleId ? { ...rule, when: [...rule.when, "not:planned"] } : rule)),
    }));
  }

  function removeFact(stepKey, outcome, ruleId, factIndex) {
    updateOutcome(stepKey, outcome, (state) => ({
      ...state,
      rules: state.rules.map((rule) =>
        rule.id === ruleId ? { ...rule, when: rule.when.filter((_, idx) => idx !== factIndex) } : rule,
      ),
    }));
  }

  function failField(stepKey, fieldName, message) {
    setFieldErrors({ [stepKey]: { [fieldName]: message } });
    setSelected(stepKey);
    const err = new Error(message);
    err.handled = true;
    throw err;
  }

  function handleApiError(caught) {
    const match = typeof caught?.field === "string" ? caught.field.match(STEP_FIELD_RE) : null;
    if (!match) return false;
    const [, stepId, fieldName] = match;
    const target = steps.find((entry) => (idFromName(entry.label) || entry.originalId) === stepId);
    if (!target) return false;
    const message =
      fieldName === "command" && /names none|names no/i.test(caught.message) ? MISSING_COMMAND_MESSAGE : caught.message;
    setFieldErrors({ [target.key]: { [fieldName]: message } });
    setSelected(target.key);
    return true;
  }

  function fields() {
    setFieldErrors({});
    if (!name.trim()) throw new Error("A workflow needs a name.");
    if (!steps.length) throw new Error("A workflow needs at least one step.");
    const ids = {};
    for (const step of steps) {
      const id = idFromName(step.label);
      if (!id) throw new Error("Every step needs a name that starts with a letter.");
      if (Object.values(ids).includes(id)) throw new Error(`Two steps are called ${step.label.trim()}.`);
      ids[step.key] = id;
    }
    const commandPayload = {};
    for (const step of steps) {
      if (step.role !== COMMAND) continue;
      const trimmedCommand = step.command.trim();
      if (!trimmedCommand) failField(step.key, "command", MISSING_COMMAND_MESSAGE);
      const trimmedTimeout = step.timeoutSeconds.trim();
      if (trimmedTimeout !== "" && !/^\d+$/.test(trimmedTimeout)) {
        failField(step.key, "timeout_seconds", INVALID_TIMEOUT_MESSAGE);
      }
      commandPayload[step.key] = {
        command: trimmedCommand,
        timeout_seconds: trimmedTimeout === "" ? null : Number.parseInt(trimmedTimeout, 10),
      };
    }
    const taken = Object.values(ids);
    const endId = hasEnd ? ["done", "finished", "end_of_workflow"].find((id) => !taken.includes(id)) : null;
    const roleOf = Object.fromEntries(steps.map((step) => [ids[step.key], step.role]));

    const resolveTarget = (chosen, index) => {
      if (chosen === NEXT) return steps[index + 1] ? ids[steps[index + 1].key] : endId;
      if (chosen === END) return endId;
      if (chosen !== STOP) return ids[chosen] ?? null;
      return null;
    };

    const usesRoutes = steps.some((step) => {
      if (step.role === ROUTE || step.freeze || step.maxVisits !== null) return true;
      return outcomesOf(step.role).some((outcome, at) => {
        const state = step.outcomes[outcome];
        if (!state) return false;
        if (state.rules.length > 0) return true;
        const to = resolveTarget(state.fallback.to, steps.indexOf(step));
        if (!to || state.fallback.carry_output === null) return false;
        const agent = to !== endId && !roleOf[to].startsWith("_builtin:");
        return state.fallback.carry_output !== (agent && at !== 0);
      });
    });

    if (usesRoutes) {
      const saved = steps.map((step, index) => {
        const stepTitle = step.label.trim() || `Step ${index + 1}`;
        const routes = [];
        outcomesOf(step.role).forEach((outcome, at) => {
          const state = step.outcomes[outcome] ?? { rules: [], fallback: { to: STOP, carry_output: null } };
          for (const rule of state.rules) {
            const to = resolveTarget(rule.to, index);
            if (!to) continue;
            if (!rule.when.length) throw new Error(`${stepTitle}: each conditional rule needs at least one condition.`);
            for (const fact of rule.when) {
              const problem = factError(fact, stepTitle);
              if (problem) throw new Error(problem);
            }
            routes.push({
              outcome,
              to,
              when: rule.when.map((fact) => fact.trim()),
              carry_output: Boolean(rule.carry_output),
            });
          }
          const fallbackTo = resolveTarget(state.fallback.to, index);
          if (fallbackTo) {
            const agent = fallbackTo !== endId && !roleOf[fallbackTo].startsWith("_builtin:");
            const carry =
              state.fallback.carry_output !== null ? Boolean(state.fallback.carry_output) : agent && at !== 0;
            routes.push({ outcome, to: fallbackTo, when: [], carry_output: carry });
          }
        });
        const entry = {
          id: ids[step.key],
          role: step.role,
          policy: step.role === GATE ? step.policy || null : null,
          ...commandPayload[step.key],
          routes,
        };
        if (step.originalId) entry.original_id = step.originalId;
        if (step.freeze) entry.freeze = true;
        if (step.maxVisits !== null) entry.max_visits = step.maxVisits;
        return entry;
      });
      if (endId) saved.push({ id: endId, role: LAST, policy: null, routes: [] });
      return { name: name.trim(), steps: saved };
    }

    const saved = steps.map((step, index) => {
      const outcomes = outcomesOf(step.role);
      const then = {};
      outcomes.forEach((outcome, at) => {
        const chosen = step.outcomes[outcome]?.fallback.to ?? STOP;
        const to = resolveTarget(chosen, index);
        if (!to) return;
        const agent = to !== endId && !roleOf[to].startsWith("_builtin:");
        then[outcome] = { to, carry_output: agent && at !== 0 };
      });
      return {
        id: ids[step.key],
        role: step.role,
        policy: step.role === GATE ? step.policy || null : null,
        ...commandPayload[step.key],
        then,
      };
    });
    if (endId) saved.push({ id: endId, role: LAST, policy: null, then: {} });
    return { name: name.trim(), steps: saved };
  }

  const titleOf = (step, index) => step.label.trim() || `step ${index + 1}`;
  const titledSteps = steps.map((entry, at) => ({ ...entry, title: titleOf(entry, at) }));
  const index = Math.max(
    0,
    steps.findIndex((step) => step.key === selected),
  );
  const step = steps[index];
  const below = titledSteps[index + 1];

  const resolveRowTarget = (chosen, at) => {
    if (chosen === NEXT) return at + 1 < steps.length || hasEnd ? at + 1 : null;
    if (chosen === END) return steps.length;
    if (chosen !== STOP) {
      const targetIndex = steps.findIndex((other) => other.key === chosen);
      return targetIndex >= 0 ? targetIndex : null;
    }
    return null;
  };

  // The graph: live preview of every step, its conditional rules, and its fallbacks.
  const rows = steps.map((entry, at) => {
    const routes = [];
    const stops = [];
    const nexts = [];
    let on = false;
    const outcomesList = outcomesOf(entry.role);
    outcomesList.forEach((outcome, outcomeIndex) => {
      const state = entry.outcomes[outcome] ?? { rules: [], fallback: { to: STOP } };
      for (const rule of state.rules) {
        const to = resolveRowTarget(rule.to, at);
        const words = shortRouteWords(entry.role, { outcome, when: rule.when });
        if (to === at + 1) {
          on = true;
          nexts.push(words);
        } else if (to === null) {
          stops.push(words);
        } else {
          routes.push({ to, words });
        }
      }
      const fallbackTo = resolveRowTarget(state.fallback.to, at);
      const fallbackWords = shortRouteWords(entry.role, { outcome, when: [] });
      if (fallbackTo === at + 1) {
        on = true;
        if (outcomeIndex !== 0 || (entry.role === ROUTE && state.rules.length > 0)) nexts.push(fallbackWords);
      } else if (fallbackTo === null) {
        stops.push(fallbackWords);
      } else {
        routes.push({ to: fallbackTo, words: fallbackWords });
      }
    });
    const who = entry.role === ROUTE ? "Foreman" : (doneBy(entry.role)?.label ?? entry.role);
    return { key: entry.key, title: titleOf(entry, at), who, on, routes, stops, nexts };
  });

  const stepMeta = step
    ? [step.freeze ? "Freezes files" : null, step.maxVisits !== null ? `max ${step.maxVisits} visits` : null]
        .filter(Boolean)
        .join(" · ")
    : "";
  const knownLabels = (vocabulary?.labels ?? []).map((item) =>
    typeof item === "string" ? { name: item, description: "" } : item,
  );
  const knownGroups = (vocabulary?.path_groups ?? []).map((item) =>
    typeof item === "string" ? { name: item, patterns: [] } : item,
  );
  const stepIdsForVisits = steps.map((entry, at) => ({
    id: idFromName(entry.label) || entry.originalId || `step_${at + 1}`,
    title: titleOf(entry, at),
  }));

  return (
    <DefinitionDialog
      open={open}
      kind="workflow"
      projectId={projectId}
      definition={isNew ? null : workflow}
      copyOf={workflow.id}
      name={name}
      fields={fields}
      dirty={dirty}
      existingIds={existingIds}
      onClose={onClose}
      onSaved={onSaved}
      onError={handleApiError}
      className="dialog--workflow"
    >
      <Field label="Name" value={name} onChange={(event) => setName(event.target.value)} data-autofocus />
      <datalist id={labelsListId}>
        {knownLabels.map((item) => (
          <option key={item.name} value={item.name} />
        ))}
      </datalist>
      <datalist id={groupsListId}>
        {knownGroups.map((item) => (
          <option key={item.name} value={item.name} />
        ))}
      </datalist>
      <div className="wf-editor">
        <div className="wf-editor__graph">
          <div className="wf-editor__heading">
            <span className="field__label">Steps</span>
            <Button onClick={add}>Add a step</Button>
          </div>
          <WorkflowGraph rows={rows} end={hasEnd} selected={step?.key} onSelect={setSelected} label="Steps" />
        </div>
        {step ? (
          <div className="wf-editor__step" role="group" aria-label={`Step ${index + 1}`}>
            <Field
              label="Step name"
              aria-label={`Name of step ${index + 1}`}
              placeholder="Step name"
              value={step.label}
              onChange={(event) => change(step.key, { label: event.target.value })}
            />
            <div className="field">
              <label className="field__label" htmlFor={whoId}>
                Done by
              </label>
              <select
                id={whoId}
                className="field__input"
                aria-label={`Who does ${titleOf(step, index)}`}
                value={step.role}
                onChange={(event) => changeRole(step, index, event.target.value)}
              >
                {vocabulary.done_by
                  .filter((entry) => entry.role !== LAST || !hasEnd || entry.role === step.role)
                  .map((entry) => (
                    <option key={entry.role} value={entry.role}>
                      {entry.label}
                    </option>
                  ))}
              </select>
            </div>
            {stepMeta ? <p className="wf-editor__meta">{stepMeta}</p> : null}
            {step.role === COMMAND ? (
              <>
                <Field
                  label="Command"
                  hint="One line, run in the task's working copy. Put a longer script in a file."
                  error={fieldErrors[step.key]?.command}
                  className="wf-editor__command"
                  placeholder="e.g. ./venv/bin/ruff check foreman tests"
                  spellCheck={false}
                  value={step.command}
                  onChange={(event) => {
                    clearStepError(step.key, "command");
                    change(step.key, { command: event.target.value });
                  }}
                />
                <Field
                  label="Time limit, seconds"
                  hint="Empty: 1800 seconds (30 minutes). 0: no limit."
                  error={fieldErrors[step.key]?.timeout_seconds}
                  inputMode="numeric"
                  placeholder="1800"
                  value={step.timeoutSeconds}
                  onChange={(event) => {
                    clearStepError(step.key, "timeout_seconds");
                    change(step.key, { timeoutSeconds: event.target.value });
                  }}
                />
              </>
            ) : null}
            {step.role === GATE ? (
              <label className="wf-editor__ending">
                <span>It stops for a user when</span>
                <select
                  className="field__input"
                  value={step.policy}
                  onChange={(event) => change(step.key, { policy: event.target.value })}
                >
                  <option value="">always</option>
                  {vocabulary.gate_policies.map((policy) => (
                    <option key={policy} value={policy}>
                      {GATE_POLICY[policy] ?? policy}
                    </option>
                  ))}
                </select>
              </label>
            ) : null}
            {outcomesOf(step.role).map((outcome, at) => {
              const state = step.outcomes[outcome] ?? { rules: [], fallback: { to: STOP, carry_output: null } };
              const chosen = state.fallback.to ?? STOP;
              const isRoute = step.role === ROUTE;
              const hasRules = state.rules.length > 0;
              const words = outcomeWords(step.role, outcome);
              const known = [NEXT, STOP, END].includes(chosen) || steps.some((entry) => entry.key === chosen);
              const fallbackOptions = targetOptions({
                steps: titledSteps,
                index,
                stepKey: step.key,
                below,
                hasEnd,
                allowNext: at === 0 || chosen === NEXT,
                chosen,
              });

              if (!hasRules && !isRoute) {
                return (
                  <div key={outcome} className="wf-editor__outcome">
                    <label className="wf-editor__ending">
                      <span>When {words}</span>
                      <select
                        className="field__input"
                        aria-label={`${titleOf(step, index)}: when ${words}`}
                        value={known ? chosen : STOP}
                        onChange={(event) =>
                          updateOutcome(step.key, outcome, (current) => ({
                            ...current,
                            fallback: { ...current.fallback, to: event.target.value },
                          }))
                        }
                      >
                        {fallbackOptions.map((option) => (
                          <option key={option.value} value={option.value}>
                            {option.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    {at === 0 ? (
                      <Button
                        variant="quiet"
                        className="wf-rule__add"
                        onClick={() => addRule(step.key, outcome, index)}
                      >
                        Add condition
                      </Button>
                    ) : null}
                  </div>
                );
              }

              return (
                <div key={outcome} className="wf-editor__outcome">
                  <span className="wf-editor__outcome-title">
                    {isRoute ? "Routes (checked in order)" : `When ${words}`}
                  </span>
                  {hasRules ? (
                    <div className="wf-rules">
                      {state.rules.map((rule, rIdx) => {
                        const ruleTargetKnown =
                          [STOP, END].includes(rule.to) || steps.some((entry) => entry.key === rule.to);
                        const ruleOptions = targetOptions({
                          steps: titledSteps,
                          index,
                          stepKey: step.key,
                          below,
                          hasEnd,
                          allowNext: false,
                          chosen: rule.to,
                        });
                        return (
                          <div key={rule.id} className="wf-rule" role="group" aria-label={`Condition ${rIdx + 1}`}>
                            <div className="wf-rule__when">
                              {rule.when.map((fact, fIdx) => {
                                const parsed = parseFactForUi(fact);
                                const preset = PRESET_BY_ID[parsed.kind] ?? PRESET_BY_ID.custom;
                                return (
                                  <div key={fIdx} className="wf-rule__fact">
                                    <div className="wf-rule__fact-row">
                                      <span className="wf-rule__lead">{fIdx === 0 ? "If" : "And"}</span>
                                      <select
                                        className="field__input"
                                        aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1}`}
                                        value={parsed.kind}
                                        onChange={(event) => {
                                          const nextKind = event.target.value;
                                          const nextStep =
                                            nextKind === "visits"
                                              ? parsed.step || stepIdsForVisits[0]?.id || "develop"
                                              : parsed.step;
                                          let nextValue = parsed.value;
                                          if ((nextKind === "label" || nextKind === "not:label") && !knownLabels.some((l) => l.name === nextValue)) {
                                            nextValue = knownLabels[0]?.name ?? nextValue;
                                          } else if (
                                            (nextKind === "changed" || nextKind === "not:changed") &&
                                            !knownGroups.some((g) => g.name === nextValue)
                                          ) {
                                            nextValue = knownGroups[0]?.name ?? nextValue;
                                          }
                                          updateFact(
                                            step.key,
                                            outcome,
                                            rule.id,
                                            fIdx,
                                            formatFactFromUi({ ...parsed, kind: nextKind, value: nextValue, step: nextStep }),
                                          );
                                        }}
                                      >
                                        {FACT_PRESETS.map((item) => (
                                          <option key={item.id} value={item.id}>
                                            {item.label}
                                          </option>
                                        ))}
                                      </select>
                                      {rule.when.length > 1 ? (
                                        <Button
                                          variant="quiet"
                                          aria-label={`Remove fact ${fIdx + 1} from condition ${rIdx + 1}`}
                                          onClick={() => removeFact(step.key, outcome, rule.id, fIdx)}
                                        >
                                          ×
                                        </Button>
                                      ) : null}
                                    </div>
                                    {preset.param === "label" ? (
                                      <div className="wf-rule__param">
                                        {knownLabels.length === 1 &&
                                        (!parsed.value || parsed.value === knownLabels[0].name) ? (
                                          <div className="wf-rule__static">
                                            <Mono>{knownLabels[0].name}</Mono>
                                            {knownLabels[0].description ? (
                                              <span className="wf-rule__word">{knownLabels[0].description}</span>
                                            ) : null}
                                          </div>
                                        ) : knownLabels.length > 0 ? (
                                          <>
                                            <select
                                              className="field__input"
                                              aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1} label`}
                                              value={parsed.value}
                                              onChange={(event) =>
                                                updateFact(
                                                  step.key,
                                                  outcome,
                                                  rule.id,
                                                  fIdx,
                                                  formatFactFromUi({ ...parsed, value: event.target.value }),
                                                )
                                              }
                                            >
                                              {parsed.value && !knownLabels.some((item) => item.name === parsed.value) ? (
                                                <option value={parsed.value}>
                                                  {parsed.value} (not defined on this project)
                                                </option>
                                              ) : null}
                                              {knownLabels.map((item) => (
                                                <option key={item.name} value={item.name}>
                                                  {item.name}
                                                </option>
                                              ))}
                                            </select>
                                            {(() => {
                                              const desc = knownLabels.find(
                                                (item) => item.name === parsed.value,
                                              )?.description;
                                              return desc ? <span className="wf-rule__word">{desc}</span> : null;
                                            })()}
                                          </>
                                        ) : (
                                          <>
                                            <input
                                              className="field__input"
                                              list={labelsListId}
                                              aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1} label`}
                                              placeholder="Task label"
                                              value={parsed.value}
                                              onChange={(event) =>
                                                updateFact(
                                                  step.key,
                                                  outcome,
                                                  rule.id,
                                                  fIdx,
                                                  formatFactFromUi({ ...parsed, value: event.target.value }),
                                                )
                                              }
                                            />
                                            <span className="wf-rule__word">
                                              No labels yet. Add them in Project settings → General.
                                            </span>
                                          </>
                                        )}
                                      </div>
                                    ) : null}
                                    {preset.param === "group" ? (
                                      <div className="wf-rule__param">
                                        {knownGroups.length === 1 &&
                                        (!parsed.value || parsed.value === knownGroups[0].name) ? (
                                          <div className="wf-rule__static">
                                            <Mono>{knownGroups[0].name}</Mono>
                                            {knownGroups[0].patterns?.length ? (
                                              <span className="wf-rule__word">
                                                {knownGroups[0].patterns.join(", ")}
                                              </span>
                                            ) : null}
                                          </div>
                                        ) : knownGroups.length > 0 ? (
                                          <>
                                            <select
                                              className="field__input"
                                              aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1} path group`}
                                              value={parsed.value}
                                              onChange={(event) =>
                                                updateFact(
                                                  step.key,
                                                  outcome,
                                                  rule.id,
                                                  fIdx,
                                                  formatFactFromUi({ ...parsed, value: event.target.value }),
                                                )
                                              }
                                            >
                                              {parsed.value && !knownGroups.some((item) => item.name === parsed.value) ? (
                                                <option value={parsed.value}>
                                                  {parsed.value} (not defined on this project)
                                                </option>
                                              ) : null}
                                              {knownGroups.map((item) => (
                                                <option key={item.name} value={item.name}>
                                                  {item.name}
                                                </option>
                                              ))}
                                            </select>
                                            {(() => {
                                              const patterns = knownGroups.find(
                                                (item) => item.name === parsed.value,
                                              )?.patterns;
                                              return patterns?.length ? (
                                                <span className="wf-rule__word">{patterns.join(", ")}</span>
                                              ) : null;
                                            })()}
                                          </>
                                        ) : (
                                          <>
                                            <input
                                              className="field__input"
                                              list={groupsListId}
                                              aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1} path group`}
                                              placeholder="Path group name"
                                              value={parsed.value}
                                              onChange={(event) =>
                                                updateFact(
                                                  step.key,
                                                  outcome,
                                                  rule.id,
                                                  fIdx,
                                                  formatFactFromUi({ ...parsed, value: event.target.value }),
                                                )
                                              }
                                            />
                                            <span className="wf-rule__word">
                                              No path groups yet. Add them in Project settings → General.
                                            </span>
                                          </>
                                        )}
                                      </div>
                                    ) : null}
                                    {preset.param === "groups" ? (
                                      <div className="wf-rule__param">
                                        <input
                                          className="field__input"
                                          list={groupsListId}
                                          aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1} path group`}
                                          placeholder="Path groups, comma-separated"
                                          value={parsed.value}
                                          onChange={(event) =>
                                            updateFact(
                                              step.key,
                                              outcome,
                                              rule.id,
                                              fIdx,
                                              formatFactFromUi({ ...parsed, value: event.target.value }),
                                            )
                                          }
                                        />
                                      </div>
                                    ) : null}
                                    {preset.param === "visits" ? (
                                      <div className="wf-rule__param">
                                        <div className="wf-rule__visits">
                                          <select
                                            className="field__input"
                                            aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1} step`}
                                            value={parsed.step}
                                            onChange={(event) =>
                                              updateFact(
                                                step.key,
                                                outcome,
                                                rule.id,
                                                fIdx,
                                                formatFactFromUi({ ...parsed, step: event.target.value }),
                                              )
                                            }
                                          >
                                            {!stepIdsForVisits.some((s) => s.id === parsed.step) && parsed.step ? (
                                              <option value={parsed.step}>{parsed.step}</option>
                                            ) : null}
                                            {stepIdsForVisits.map((s) => (
                                              <option key={s.id} value={s.id}>
                                                {s.title}
                                              </option>
                                            ))}
                                          </select>
                                          <input
                                            className="field__input wf-rule__count"
                                            type="number"
                                            min="1"
                                            aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1} visits`}
                                            value={parsed.count}
                                            onChange={(event) =>
                                              updateFact(
                                                step.key,
                                                outcome,
                                                rule.id,
                                                fIdx,
                                                formatFactFromUi({ ...parsed, count: event.target.value }),
                                              )
                                            }
                                          />
                                          <span className="wf-rule__word">times</span>
                                        </div>
                                      </div>
                                    ) : null}
                                    {preset.param === "custom" ? (
                                      <div className="wf-rule__param">
                                        <input
                                          className="field__input"
                                          aria-label={`Condition ${rIdx + 1} fact ${fIdx + 1} expression`}
                                          placeholder="e.g. label:unclear"
                                          value={parsed.value}
                                          onChange={(event) =>
                                            updateFact(
                                              step.key,
                                              outcome,
                                              rule.id,
                                              fIdx,
                                              formatFactFromUi({ ...parsed, value: event.target.value }),
                                            )
                                          }
                                        />
                                      </div>
                                    ) : null}
                                  </div>
                                );
                              })}
                              <Button
                                variant="quiet"
                                className="wf-rule__and"
                                aria-label={`Add fact to condition ${rIdx + 1}`}
                                onClick={() => addFact(step.key, outcome, rule.id)}
                              >
                                + And
                              </Button>
                            </div>
                            <div className="wf-rule__fact-row">
                              <span className="wf-rule__lead">Then</span>
                              <select
                                className="field__input"
                                aria-label={`Condition ${rIdx + 1} destination`}
                                value={ruleTargetKnown ? rule.to : STOP}
                                onChange={(event) => updateRule(step.key, outcome, rule.id, { to: event.target.value })}
                              >
                                {ruleOptions.map((option) => (
                                  <option key={option.value} value={option.value}>
                                    {option.label}
                                  </option>
                                ))}
                              </select>
                            </div>
                            <div className="wf-rule__actions">
                              {state.rules.length > 1 ? (
                                <>
                                  <Button
                                    variant="quiet"
                                    disabled={rIdx === 0}
                                    aria-label={`Move condition ${rIdx + 1} up`}
                                    onClick={() => moveRule(step.key, outcome, rIdx, -1)}
                                  >
                                    Up
                                  </Button>
                                  <Button
                                    variant="quiet"
                                    disabled={rIdx === state.rules.length - 1}
                                    aria-label={`Move condition ${rIdx + 1} down`}
                                    onClick={() => moveRule(step.key, outcome, rIdx, 1)}
                                  >
                                    Down
                                  </Button>
                                </>
                              ) : null}
                              <Button
                                variant="quiet"
                                aria-label={`Remove condition ${rIdx + 1}`}
                                onClick={() => removeRule(step.key, outcome, rule.id)}
                              >
                                Remove
                              </Button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  ) : null}
                  <label className="wf-editor__ending">
                    <span>Otherwise</span>
                    <select
                      className="field__input"
                      aria-label={
                        isRoute
                          ? `${titleOf(step, index)}: otherwise`
                          : `${titleOf(step, index)}: when ${words} otherwise`
                      }
                      value={known ? chosen : STOP}
                      onChange={(event) =>
                        updateOutcome(step.key, outcome, (current) => ({
                          ...current,
                          fallback: { ...current.fallback, to: event.target.value },
                        }))
                      }
                    >
                      {fallbackOptions.map((option) => (
                        <option key={option.value} value={option.value}>
                          {option.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <Button
                    variant="quiet"
                    className="wf-rule__add"
                    onClick={() => addRule(step.key, outcome, index)}
                  >
                    Add condition
                  </Button>
                </div>
              );
            })}
            <div className="wf-editor__moves">
              <Button
                variant="quiet"
                disabled={index === 0}
                aria-label={`Move ${titleOf(step, index)} up`}
                onClick={() => move(index, -1)}
              >
                Move up
              </Button>
              <Button
                variant="quiet"
                disabled={index === steps.length - 1}
                aria-label={`Move ${titleOf(step, index)} down`}
                onClick={() => move(index, 1)}
              >
                Move down
              </Button>
              <Button variant="quiet" aria-label={`Remove ${titleOf(step, index)}`} onClick={() => remove(step.key)}>
                Remove step
              </Button>
            </div>
          </div>
        ) : null}
      </div>
    </DefinitionDialog>
  );
}
