import React, { useId, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { getProjectDefinitions } from "../../api/definitions";
import { setTaskOverrides } from "../../api/tasks";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { SectionHeading } from "../../ui/SectionHeading";
import { useNotice } from "../../ui/Toast";
import {
  applyOverrides,
  currentGateOverride,
  currentStart,
  gateChoices,
  ladderModelsOf,
  overrideGates,
  overrideSteps,
} from "./taskWords";

function GateRow({ gate, value, onChange }) {
  const id = useId();
  const hintId = useId();
  return (
    <div className="overrides__row">
      <label className="field__label" htmlFor={id}>
        Who decides {gate.label.toLowerCase()}
      </label>
      <select
        id={id}
        className="field__input"
        aria-describedby={hintId}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">No override</option>
        {gateChoices().map((choice) => (
          <option key={choice.value} value={choice.value}>
            {choice.word}
          </option>
        ))}
      </select>
      <span id={hintId} className="overrides__hint">
        Overrides Project settings › General › Who decides.
      </span>
    </div>
  );
}

/** Where the model a step runs on is set: on its role, or else the project's default. */
export function modelSettingWords(role) {
  const models = role?.model_ladder?.length ? role.model_ladder : role?.model ? [role.model] : [];
  if (role && models.length) return `Overrides Settings › Roles › ${role.name} › Models.`;
  return "Overrides Project settings › General › Models (the default model).";
}

/** One of the models the project has configured; a model is added on a role, not here. */
function StepRow({ step, role, value, models, onChange }) {
  const id = useId();
  const hintId = useId();
  // What the task already has stays choosable even if no role names it any more.
  const choices = value && !models.includes(value) ? [value, ...models] : models;
  return (
    <div className="overrides__row">
      <label className="field__label" htmlFor={id}>
        Model for {step.label.toLowerCase()}
      </label>
      <select
        id={id}
        className="field__input"
        aria-describedby={hintId}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">No override</option>
        {choices.map((model) => (
          <option key={model} value={model}>
            {model}
          </option>
        ))}
      </select>
      <span id={hintId} className="overrides__hint">
        {modelSettingWords(role)}
      </span>
    </div>
  );
}

/** The model every step starts on among its role's models, when a role lists several. */
function StartRow({ value, models, onChange }) {
  const id = useId();
  const hintId = useId();
  const choices = value && !models.includes(value) ? [value, ...models] : models;
  return (
    <div className="overrides__row">
      <label className="field__label" htmlFor={id}>
        Start on
      </label>
      <select
        id={id}
        className="field__input"
        aria-describedby={hintId}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">The first model of each role</option>
        {choices.map((model) => (
          <option key={model} value={model}>
            {model}
          </option>
        ))}
      </select>
      <span id={hintId} className="overrides__hint">
        Starts on this model and moves up only after failures.
      </span>
    </div>
  );
}

/**
 * Overrides for this task: who decides at its gates, and which model runs a
 * step. Only what is set here applies to this task; empty means the
 * project's setting or the role's model. Saved over PATCH executor_overrides,
 * merging per field so concurrent edits elsewhere are never overwritten.
 */
export function Overrides({ task, workflow, onSaved }) {
  const client = useApiClient();
  // The models to choose from are the project's: its default, the ones its roles name, the known ones.
  const definitions = useResource(
    ["project-definitions", task.project_id],
    (api, options) => getProjectDefinitions(api, task.project_id, options),
    { enabled: Boolean(task.project_id) },
  );
  const models = definitions.data?.vocabulary.models ?? [];
  const ladderModels = ladderModelsOf(workflow, definitions.data?.roles);
  const gates = overrideGates(workflow);
  const steps = overrideSteps(workflow);
  const stored = JSON.stringify(task.executor_overrides ?? {});
  // What can be overridden, as text: the same workflow read again is the
  // same text, so a background refresh does not wipe what is being typed.
  const shape = JSON.stringify([gates.map((gate) => gate.policy), steps.map((step) => step.id)]);
  const serverGates = Object.fromEntries(gates.map((gate) => [gate.policy, currentGateOverride(task, gate.policy)]));
  const serverModels = Object.fromEntries(steps.map((step) => [step.id, task.executor_overrides?.models?.[step.id] ?? ""]));
  const serverStart = currentStart(task);

  const [gateValues, setGateValues] = useState(() => serverGates);
  const [modelValues, setModelValues] = useState(() => serverModels);
  const [startValue, setStartValue] = useState(() => serverStart);
  const [baseline, setBaseline] = useState(() => ({ gates: serverGates, models: serverModels, start: serverStart }));
  const [dirtyGates, setDirtyGates] = useState(() => new Set());
  const [dirtyModels, setDirtyModels] = useState(() => new Set());
  const [dirtyStart, setDirtyStart] = useState(false);
  const [conflicts, setConflicts] = useState(() => new Set());
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useNotice();

  // Merge background refreshes per override field so untouched choices pick up
  // server updates while keeping the user's unsaved edits.
  const read = `${stored}\n${shape}`;
  const [shown, setShown] = useState(read);
  const [shownTask, setShownTask] = useState(task.id);
  const hasDirty = dirtyGates.size > 0 || dirtyModels.size > 0 || dirtyStart;
  if (shownTask !== task.id || (shown !== read && !hasDirty)) {
    setShownTask(task.id);
    setShown(read);
    setGateValues(serverGates);
    setModelValues(serverModels);
    setStartValue(serverStart);
    setBaseline({ gates: serverGates, models: serverModels, start: serverStart });
    setDirtyGates(new Set());
    setDirtyModels(new Set());
    setDirtyStart(false);
    setConflicts(new Set());
  } else if (shown !== read) {
    const nextGates = { ...gateValues };
    const nextModels = { ...modelValues };
    const nextConflicts = new Set(conflicts);
    for (const gate of gates) {
      const p = gate.policy;
      if (!dirtyGates.has(p)) nextGates[p] = serverGates[p];
      else if (serverGates[p] !== baseline.gates[p] && serverGates[p] !== gateValues[p]) nextConflicts.add(p);
    }
    for (const step of steps) {
      const id = step.id;
      if (!dirtyModels.has(id)) nextModels[id] = serverModels[id];
      else if (serverModels[id] !== baseline.models[id] && serverModels[id] !== modelValues[id]) nextConflicts.add(id);
    }
    let nextStart = startValue;
    if (!dirtyStart) nextStart = serverStart;
    else if (serverStart !== baseline.start && serverStart !== startValue) nextConflicts.add("Start on");

    setShown(read);
    setGateValues(nextGates);
    setModelValues(nextModels);
    setStartValue(nextStart);
    setBaseline({ gates: serverGates, models: serverModels, start: serverStart });
    setConflicts(nextConflicts);
  }

  if (!gates.length && !steps.length) return null;

  const showStart = steps.length > 0 && (ladderModels.length > 0 || Boolean(startValue));

  async function save(event) {
    event.preventDefault();
    if (conflicts.size > 0) {
      const names = [...conflicts].join(", ");
      setConflicts(new Set());
      setNotice({
        error: true,
        text: `Overrides changed elsewhere while you were editing (${names}). Click Save overrides again to overwrite.`,
      });
      return;
    }
    const changedGates = Object.fromEntries([...dirtyGates].map((policy) => [policy, gateValues[policy] ?? ""]));
    const changedModels = Object.fromEntries([...dirtyModels].map((stepId) => [stepId, modelValues[stepId] ?? ""]));
    const startChange = dirtyStart && startValue !== serverStart ? startValue : undefined;
    setSaving(true);
    setNotice(null);
    try {
      await setTaskOverrides(
        client,
        task.id,
        applyOverrides(task.executor_overrides, { gates: changedGates, models: changedModels, start: startChange }),
      );
      setDirtyGates(new Set());
      setDirtyModels(new Set());
      setDirtyStart(false);
      setConflicts(new Set());
      setNotice({ error: false, text: "Saved." });
      onSaved();
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="task-section" aria-labelledby="task-overrides">
      <SectionHeading
        id="task-overrides"
        title="Overrides for this task"
        note="Empty uses the setting named under each row."
      />
      <form className="overrides" onSubmit={save} noValidate>
        {gates.map((gate) => (
          <GateRow
            key={gate.policy}
            gate={gate}
            value={gateValues[gate.policy] ?? ""}
            onChange={(value) => {
              setGateValues((all) => ({ ...all, [gate.policy]: value }));
              setDirtyGates((prev) => {
                const next = new Set(prev);
                if (value === serverGates[gate.policy]) next.delete(gate.policy);
                else next.add(gate.policy);
                return next;
              });
              setConflicts((prev) => {
                if (!prev.has(gate.policy)) return prev;
                const next = new Set(prev);
                next.delete(gate.policy);
                return next;
              });
            }}
          />
        ))}
        {steps.map((step) => (
          <StepRow
            key={step.id}
            step={step}
            role={(workflow?.roles ?? []).find((role) => role.id === step.role)}
            value={modelValues[step.id] ?? ""}
            models={models}
            onChange={(value) => {
              setModelValues((all) => ({ ...all, [step.id]: value }));
              setDirtyModels((prev) => {
                const next = new Set(prev);
                if (value === serverModels[step.id]) next.delete(step.id);
                else next.add(step.id);
                return next;
              });
              setConflicts((prev) => {
                if (!prev.has(step.id)) return prev;
                const next = new Set(prev);
                next.delete(step.id);
                return next;
              });
            }}
          />
        ))}
        {showStart ? (
          <StartRow
            value={startValue}
            models={ladderModels}
            onChange={(value) => {
              setStartValue(value);
              setDirtyStart(value !== serverStart);
              setConflicts((prev) => {
                if (!prev.has("Start on")) return prev;
                const next = new Set(prev);
                next.delete("Start on");
                return next;
              });
            }}
          />
        ) : null}
        <div className="overrides__actions">
          <Button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save overrides"}
          </Button>
          {notice ? (
            <span className="notice notice--error" role="alert">
              {notice.text}
            </span>
          ) : null}
        </div>
      </form>
    </section>
  );
}
