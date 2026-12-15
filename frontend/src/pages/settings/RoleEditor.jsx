import React, { useEffect, useId, useState } from "react";

import { Button } from "../../ui/Button";
import { Field } from "../../ui/Field";
import { humanize } from "../../ui/format";
import { BACKEND_NAMES } from "./definitionWords";
import { DefinitionDialog } from "./DefinitionDialog";

function Ticks({ legend, names, chosen, onChange, label = (name) => name }) {
  function toggle(name) {
    onChange(chosen.includes(name) ? chosen.filter((entry) => entry !== name) : [...chosen, name]);
  }
  return (
    <fieldset className="ticks">
      <legend className="visually-hidden">{legend}</legend>
      {names.map((name) => (
        <label key={name} className="ticks__label">
          <input type="checkbox" className="checkbox" checked={chosen.includes(name)} onChange={() => toggle(name)} />
          {label(name)}
        </label>
      ))}
    </fieldset>
  );
}

// The choice that opens a field for a model the list does not have.
const OTHER = "_other";

/**
 * One model of a role: chosen from the project's list, or typed when the list
 * does not have it. The first model may be left to the project's default; a
 * model it moves up to is always named.
 */
function ModelPicker({ label, value, models, defaultLabel, onChange, onRemove }) {
  const id = useId();
  // A model the list does not have is typed; so is one just picked as "Type a model id…".
  const [typing, setTyping] = useState(false);
  const other = typing || (Boolean(value) && !models.includes(value));
  return (
    <div className="field">
      <label className="field__label" htmlFor={id}>
        {label}
      </label>
      <select
        id={id}
        className="field__input"
        value={other ? OTHER : value}
        onChange={(event) => {
          const picked = event.target.value;
          setTyping(picked === OTHER);
          onChange(picked === OTHER ? "" : picked);
        }}
      >
        {defaultLabel !== null ? <option value="">{defaultLabel}</option> : <option value="">Choose a model</option>}
        {models.map((entry) => (
          <option key={entry} value={entry}>
            {entry}
          </option>
        ))}
        <option value={OTHER}>Type a model id…</option>
      </select>
      {other ? (
        <input
          className="field__input"
          aria-label={`${label} id`}
          placeholder="Model id, as the agent program takes it"
          spellCheck={false}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
      ) : null}
      {onRemove ? (
        <Button inRow variant="quiet" onClick={onRemove}>
          Remove {label.toLowerCase()}
        </Button>
      ) : null}
    </div>
  );
}

/**
 * One role, as a form: what it is called, the model, the tools, how its run
 * ends, its limits and its prompt. `role` is the role being edited; with
 * `isNew` it is the role a new one starts as a copy of.
 */
/** What an approval needs of each criterion of a review, in words (ADR-0041 section 2). */
const APPROVE_NEEDS = [
  ["checked", "Each criterion checked: a check it ran, a file it read, or its judgement with a reason"],
  ["ran", "A check that ran for each criterion, or its judgement with a reason"],
  ["stated", "The reviewer's word"],
];

/** What a role may change on the task's branch (ADR-0041 section 5): its choices, in words. */
const WRITE_SCOPES = [
  ["unset", "Not said: its commits are not checked"],
  ["none", "Nothing: it changes no file"],
  ["all", "Any file"],
  ["paths", "Only these paths"],
];

function scopeMode(scope) {
  if (scope === undefined || scope === null) return "unset";
  return Array.isArray(scope) ? "paths" : scope;
}

export function RoleEditor({ open, projectId, role, isNew = false, vocabulary, existingIds = [], onClose, onSaved }) {
  const backendId = useId();
  const escalateId = useId();
  const endsId = useId();
  const everyId = useId();
  const needsId = useId();
  const scopeId = useId();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [openReads, setOpenReads] = useState(false);
  const [backend, setBackend] = useState("claude_code");
  // Its models, cheapest first; the first may be empty (the project's default).
  const [models, setModels] = useState([""]);
  const [escalateAfter, setEscalateAfter] = useState("2");
  const [every, setEvery] = useState(false);
  const [tools, setTools] = useState([]);
  const [ends, setEnds] = useState("done");
  const [decisions, setDecisions] = useState([]);
  const [approveNeeds, setApproveNeeds] = useState("checked");
  const [scopeKind, setScopeKind] = useState("unset");
  // A role run in a sandbox or with no command never works on the branch: it changes nothing.
  const branchless = role?.run_scope === "none" || role?.run_scope === "sandbox";
  const [scopePaths, setScopePaths] = useState("");
  const [minutes, setMinutes] = useState("");
  const [cost, setCost] = useState("");
  const [prompt, setPrompt] = useState("");
  const [initialSnapshot, setInitialSnapshot] = useState("");

  useEffect(() => {
    if (!open || !role) return;
    const initName = isNew ? "" : role.name;
    const initDescription = role.description;
    const initBackend = role.backend || "claude_code";
    const initModels = role.models?.length ? role.models : role.model ? [role.model] : [""];
    const initEscalate = String(role.escalate_after ?? 2);
    const initEvery = role.tools.every;
    const initTools = role.tools.chosen;
    const initEnds = role.ends;
    const initDecisions = role.decisions;
    const initApproveNeeds = role.approve_needs ?? "checked";
    // A role with no branch to change keeps what it says: "not said" stays, so saving an
    // unrelated field does not turn the check on.
    const initScopeKind = scopeMode(role.write_scope);
    const initScopePaths = Array.isArray(role.write_scope) ? role.write_scope.join("\n") : "";
    const initMinutes = String(role.timeout_minutes);
    const initCost = String(role.max_cost_usd);
    const initPrompt = role.prompt;

    setName(initName);
    setDescription(initDescription);
    setBackend(initBackend);
    setOpenReads(!isNew && Boolean(role.accept_open_reads));
    setModels(initModels);
    setEscalateAfter(initEscalate);
    setEvery(initEvery);
    setTools(initTools);
    setEnds(initEnds);
    setDecisions(initDecisions);
    setApproveNeeds(initApproveNeeds);
    setScopeKind(initScopeKind);
    setScopePaths(initScopePaths);
    setMinutes(initMinutes);
    setCost(initCost);
    setPrompt(initPrompt);
    setInitialSnapshot(
      JSON.stringify({
        name: initName,
        description: initDescription,
        backend: initBackend,
        openReads: !isNew && Boolean(role.accept_open_reads),
        models: initModels,
        escalateAfter: initEscalate,
        every: initEvery,
        tools: initTools,
        ends: initEnds,
        decisions: initDecisions,
        approveNeeds: initApproveNeeds,
        scopeKind: initScopeKind,
        scopePaths: initScopePaths,
        minutes: initMinutes,
        cost: initCost,
        prompt: initPrompt,
      }),
    );
    // The role is read again while the dialog is open; only a different role starts the form over.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, role?.id, isNew]);

  if (!role) return null;
  const known = vocabulary.tools?.[backend] ?? [];
  const backends = vocabulary.backends ?? ["claude_code", "codex", "agy"];
  const codexSandbox = backend === "codex" && role.run_scope === "sandbox";
  // agy names its models itself (gemini-4-neon-high, claude-opus-5-5-high): only its own are offered.
  const modelOptions = vocabulary.models.filter((model) =>
    backend === "agy"
      ? model.startsWith("gemini-")
      : backend === "codex"
        ? !model.startsWith("claude-")
        : !model.startsWith("gpt-") && !model.startsWith("gemini-"),
  );
  const dirty =
    Boolean(initialSnapshot) &&
    JSON.stringify({
      name,
      description,
      backend,
      openReads,
      models,
      escalateAfter,
      every,
      tools,
      ends,
      decisions,
      approveNeeds,
      scopeKind,
      scopePaths,
      minutes,
      cost,
      prompt,
    }) !== initialSnapshot;

  function changeBackend(nextBackend) {
    setBackend(nextBackend);
    if (every) setTools([]);
    setOpenReads(false);
    setModels([""]);
  }

  function fields() {
    const timeout = Number(minutes);
    const limit = Number(cost);
    const named = models.map((entry) => entry.trim());
    const hasLadder = named.length > 1;
    const failures = hasLadder ? Number(escalateAfter) : 2;
    if (codexSandbox && !openReads) throw new Error("Review and accept open reads before saving this Codex role.");
    const first = named[0] || vocabulary.default_model || "";
    if (backend === "codex" && first.startsWith("claude-")) {
      throw new Error("Choose a Codex model. The current model is for Claude Code.");
    }
    if (!name.trim()) throw new Error("A role needs a name.");
    if (named.slice(1).some((entry) => !entry)) throw new Error("Name each model it moves up to, or remove it.");
    if (hasLadder && !named[0]) throw new Error("Name the first model before the ones it moves up to.");
    if (new Set(named).size !== named.length) throw new Error("A model is listed once; it moves up to a different model.");
    if (hasLadder && (!Number.isInteger(failures) || failures < 1)) {
      throw new Error("Failures before it moves up are a whole number, 1 or more.");
    }
    if (!Number.isInteger(timeout) || timeout <= 0) throw new Error("The time limit is a whole number of minutes.");
    if (!(limit > 0)) throw new Error("The cost limit is a number above zero.");
    if (ends === "decides" && !decisions.length) throw new Error("Tick at least one decision it may give.");
    const patterns = scopePaths
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
    if (scopeKind === "paths" && !patterns.length) throw new Error("List at least one path it may change, one on each line.");
    return {
      name: name.trim(),
      description: description.trim(),
      ...(backend && backend !== role.backend ? { backend } : {}),
      ...(codexSandbox ? { accept_open_reads: openReads } : {}),
      models: named.filter(Boolean),
      escalate_after: failures,
      tools: { every, chosen: every ? [] : tools },
      ends,
      decisions: ends === "decides" ? decisions : [],
      // Only a role that returns a review verdict has one.
      ...(role.approve_needs && ends === "decides" ? { approve_needs: approveNeeds } : {}),
      write_scope: scopeKind === "unset" ? null : scopeKind === "paths" ? patterns : scopeKind,
      timeout_minutes: timeout,
      max_cost_usd: limit,
      prompt,
    };
  }

  return (
    <DefinitionDialog
      open={open}
      kind="role"
      projectId={projectId}
      definition={isNew ? null : role}
      copyOf={role.id}
      name={name}
      fields={fields}
      dirty={dirty}
      existingIds={existingIds}
      onClose={onClose}
      onSaved={onSaved}
    >
      <Field label="Name" value={name} onChange={(event) => setName(event.target.value)} data-autofocus />
      <Field label="What it does" value={description} onChange={(event) => setDescription(event.target.value)} />
      <div className="field">
        <label className="field__label" htmlFor={backendId}>
          Runs on
        </label>
        <select
          id={backendId}
          className="field__input"
          value={backend}
          onChange={(event) => changeBackend(event.target.value)}
        >
          {backends.map((entry) => (
            <option key={entry} value={entry}>
              {BACKEND_NAMES[entry] ?? entry}
            </option>
          ))}
        </select>
      </div>
      {backend === "codex" ? (
        <div className="field">
          <span className="field__hint">
            Run <code>foreman worker check-codex</code> as the worker user to list models. Codex reports tokens only.
            The dollar limit cannot stop a Codex run.
          </span>
          {codexSandbox ? (
            <label className="ticks__label">
              <input type="checkbox" className="checkbox" checked={openReads} onChange={(event) => setOpenReads(event.target.checked)} />
              I accept open reads. Codex can read outside the checkout, including credentials and other projects on the worker.
            </label>
          ) : null}
        </div>
      ) : null}
      {backend === "agy" ? (
        <div className="field">
          <span className="field__hint">
            Run <code>foreman worker check-agy</code> as the worker user to list models. agy reports tokens only.
            The dollar limit cannot stop an agy run. A sandboxed role, a role with no tools, and a role kept from web
            search cannot run on agy.
          </span>
        </div>
      ) : null}
      <ModelPicker
        // A different role starts the pickers over, so a typed model id is read again.
        key={`${role.id}-${backend}-${isNew}-first`}
        label="Model"
        value={models[0] ?? ""}
        models={modelOptions}
        defaultLabel={
          vocabulary.default_model
            ? `The project's default, ${vocabulary.default_model}`
            : projectId
              ? "The project's default"
              : "Each project's default"
        }
        onChange={(value) => setModels((all) => [value, ...all.slice(1)])}
      />
      {models.slice(1).map((entry, index) => (
        <ModelPicker
          key={`${role.id}-${backend}-${isNew}-${index}`}
          label={`Moves up to ${index + 1}`}
          value={entry}
          models={modelOptions}
          defaultLabel={null}
          onChange={(value) => setModels((all) => all.map((one, at) => (at === index + 1 ? value : one)))}
          onRemove={() => setModels((all) => all.filter((_, at) => at !== index + 1))}
        />
      ))}
      <div className="field">
        <Button inRow variant="quiet" onClick={() => setModels((all) => [...all, ""])}>
          Add a model it moves up to
        </Button>
        {models.length > 1 ? (
          <>
            <label className="field__label" htmlFor={escalateId}>
              Failures on one model before it moves up
            </label>
            <input
              id={escalateId}
              className="field__input"
              inputMode="numeric"
              value={escalateAfter}
              onChange={(event) => setEscalateAfter(event.target.value)}
            />
            <span className="field__hint">
              Cheapest first. The run ended without a result, the review sent it back or the tests failed: that is a failure.
              After the last model fails that many times, the task waits for a person.
            </span>
          </>
        ) : (
          <span className="field__hint">With one model it never moves up.</span>
        )}
      </div>

      <div className="field">
        <span className="field__label">Tools</span>
        <label className="ticks__label" htmlFor={everyId}>
          <input
            id={everyId}
            type="checkbox"
            className="checkbox"
            checked={every}
            onChange={(event) => setEvery(event.target.checked)}
          />
          Every tool the agent program has
        </label>
        {every ? null : known.length ? (
          <Ticks legend="Tools it may use" names={known} chosen={tools} onChange={setTools} />
        ) : (
          <span className="field__hint">
            {tools.length ? `Keeps the role's tool list: ${tools.join(", ")}. Codex uses the shell for reads.` : "No tools selected."}
          </span>
        )}
        {!every && known.length > 0 && !tools.length ? (
          <span className="field__hint">With none ticked it has no tool at all.</span>
        ) : null}
      </div>

      <div className="field">
        <label className="field__label" htmlFor={endsId}>
          Its run ends when
        </label>
        <select id={endsId} className="field__input" value={ends} onChange={(event) => setEnds(event.target.value)}>
          <option value="done">It says it is done</option>
          <option value="decides">It gives a decision</option>
        </select>
        {ends === "decides" ? (
          <Ticks
            legend="Decisions it may give"
            names={vocabulary.decisions}
            chosen={decisions}
            onChange={setDecisions}
            label={humanize}
          />
        ) : null}
      </div>

      {role.approve_needs && ends === "decides" ? (
        <div className="field">
          <label className="field__label" htmlFor={needsId}>
            An approval needs
          </label>
          <select id={needsId} className="field__input" value={approveNeeds} onChange={(event) => setApproveNeeds(event.target.value)}>
            {APPROVE_NEEDS.map(([value, words]) => (
              <option key={value} value={value}>
                {words}
              </option>
            ))}
          </select>
        </div>
      ) : null}

      <div className="field">
        <label className="field__label" htmlFor={scopeId}>
          Files it may change on the task's branch
        </label>
        <select id={scopeId} className="field__input" value={scopeKind} onChange={(event) => setScopeKind(event.target.value)}>
          {WRITE_SCOPES.filter(([value]) => !branchless || value === "none" || value === "unset").map(([value, words]) => (
            <option key={value} value={value}>
              {words}
            </option>
          ))}
        </select>
        {scopeKind === "paths" ? (
          <Field
            label="Paths it may change"
            hint="One pattern on each line, relative to the repository, such as docs/** or *.md."
            multiline
            spellCheck={false}
            value={scopePaths}
            onChange={(event) => setScopePaths(event.target.value)}
          />
        ) : null}
        <span className="field__hint">
          After its step, a commit that changes any other path blocks the task for a person to look at. A role that runs in a
          sandbox or runs no command changes nothing.
        </span>
      </div>

      <div className="field-pair">
        <Field label="Time limit, minutes" inputMode="numeric" value={minutes} onChange={(event) => setMinutes(event.target.value)} />
        <Field label="Cost limit, dollars" inputMode="decimal" value={cost} onChange={(event) => setCost(event.target.value)} />
      </div>

      <Field
        label="Prompt"
        hint={
          ends === "decides"
            ? "It must tell the agent to end with each decision in capitals, for example DENY: <reason>."
            : "It must tell the agent to end with {completion_marker}."
        }
        multiline
        className="definition__prompt"
        spellCheck={false}
        value={prompt}
        onChange={(event) => setPrompt(event.target.value)}
      />
    </DefinitionDialog>
  );
}
