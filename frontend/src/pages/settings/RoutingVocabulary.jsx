import React, { useId, useState } from "react";

import { Button } from "../../ui/Button";
import { Mono } from "../../ui/Mono";

// Matches foreman/domain/labels.py (_NAME).
const SLUG = /^[a-z0-9]+(?:[-_][a-z0-9]+)*$/;

function AddLabel({ onAdd, onCancel }) {
  const nameId = useId();
  const meaningId = useId();
  const [name, setName] = useState("");
  const [meaning, setMeaning] = useState("");
  const [error, setError] = useState("");

  function submit() {
    const cleanName = name.trim();
    const cleanMeaning = meaning.trim();
    if (!SLUG.test(cleanName)) {
      setError("Use lowercase letters or digits joined by '-' or '_' (e.g. unclear or needs-docs).");
      return;
    }
    if (!cleanMeaning) {
      setError("Add a short one-line meaning for this label.");
      return;
    }
    onAdd(cleanName, cleanMeaning);
  }

  return (
    <div className="rules" role="group" aria-label="New label">
      <div className="rules__add">
        <label className="visually-hidden" htmlFor={nameId}>
          Label name
        </label>
        <input
          id={nameId}
          className="field__input setting-row__input--narrow"
          type="text"
          placeholder="Name (e.g. security)"
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            setError("");
          }}
        />
        <label className="visually-hidden" htmlFor={meaningId}>
          Label meaning
        </label>
        <input
          id={meaningId}
          className="field__input"
          type="text"
          placeholder="One-line meaning"
          value={meaning}
          onChange={(event) => {
            setMeaning(event.target.value);
            setError("");
          }}
        />
        <Button onClick={submit}>Add</Button>
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {error ? (
        <span className="setting-row__error" role="alert">
          {error}
        </span>
      ) : null}
    </div>
  );
}

/**
 * Project labels (`{ name: meaning }`): used by `label:<name>` workflow routes
 * and task labels (ADR-0041). Changes update the settings draft and save with the form.
 */
export function ProjectLabels({ labels, onChange, describedBy }) {
  const [adding, setAdding] = useState(false);
  const entries = Object.entries(labels ?? {}).sort(([a], [b]) => a.localeCompare(b));

  function remove(name) {
    const { [name]: _removed, ...rest } = labels ?? {};
    onChange(rest);
  }

  return (
    <div className="rules" aria-describedby={describedBy}>
      {entries.length === 0 && !adding ? <span className="rules__none">No labels configured</span> : null}
      {entries.length > 0 ? (
        <ul className="rules__list" aria-label="Project labels">
          {entries.map(([name, meaning]) => (
            <li key={name} className="rules__item">
              <span>{name}</span>
              <span className="secondary">{meaning}</span>
              <Button variant="ghost" small aria-label={`Remove label ${name}`} onClick={() => remove(name)}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      {adding ? (
        <AddLabel
          onAdd={(name, meaning) => {
            onChange({ ...(labels ?? {}), [name]: meaning });
            setAdding(false);
          }}
          onCancel={() => setAdding(false)}
        />
      ) : (
        <div>
          <Button small icon="plus" onClick={() => setAdding(true)}>Add label</Button>
        </div>
      )}
    </div>
  );
}

function AddPathGroup({ onAdd, onCancel }) {
  const nameId = useId();
  const patternsId = useId();
  const [name, setName] = useState("");
  const [patterns, setPatterns] = useState("");
  const [error, setError] = useState("");

  function submit() {
    const cleanName = name.trim();
    const list = patterns
      .split(",")
      .map((item) => item.trim())
      .filter(Boolean);
    if (!SLUG.test(cleanName)) {
      setError("Use lowercase letters or digits joined by '-' or '_' (e.g. docs or frontend).");
      return;
    }
    if (!list.length) {
      setError("Enter at least one repository path pattern (e.g. docs/**).");
      return;
    }
    onAdd(cleanName, list);
  }

  return (
    <div className="rules" role="group" aria-label="New path group">
      <div className="rules__add">
        <label className="visually-hidden" htmlFor={nameId}>
          Path group name
        </label>
        <input
          id={nameId}
          className="field__input setting-row__input--narrow"
          type="text"
          placeholder="Group name (e.g. docs)"
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            setError("");
          }}
        />
        <label className="visually-hidden" htmlFor={patternsId}>
          Path patterns
        </label>
        <input
          id={patternsId}
          className="field__input"
          type="text"
          placeholder="Patterns, comma-separated (e.g. docs/**)"
          value={patterns}
          onChange={(event) => {
            setPatterns(event.target.value);
            setError("");
          }}
        />
        <Button onClick={submit}>Add</Button>
        <Button variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {error ? (
        <span className="setting-row__error" role="alert">
          {error}
        </span>
      ) : null}
    </div>
  );
}

/**
 * Project path groups (`{ name: [pattern, ...] }`): used by `changed:<group>`
 * and `changed_only:<group>` workflow routes (ADR-0041).
 */
export function PathGroups({ groups, onChange, describedBy }) {
  const [adding, setAdding] = useState(false);
  const entries = Object.entries(groups ?? {}).sort(([a], [b]) => a.localeCompare(b));

  function remove(name) {
    const { [name]: _removed, ...rest } = groups ?? {};
    onChange(rest);
  }

  return (
    <div className="rules" aria-describedby={describedBy}>
      {entries.length === 0 && !adding ? <span className="rules__none">No path groups configured</span> : null}
      {entries.length > 0 ? (
        <ul className="rules__list" aria-label="Path groups">
          {entries.map(([name, patterns]) => (
            <li key={name} className="rules__item">
              <span>{name}</span>
              <Mono>{(patterns ?? []).join(", ")}</Mono>
              <Button variant="ghost" small aria-label={`Remove path group ${name}`} onClick={() => remove(name)}>
                Remove
              </Button>
            </li>
          ))}
        </ul>
      ) : null}
      {adding ? (
        <AddPathGroup
          onAdd={(name, list) => {
            onChange({ ...(groups ?? {}), [name]: list });
            setAdding(false);
          }}
          onCancel={() => setAdding(false)}
        />
      ) : (
        <div>
          <Button small icon="plus" onClick={() => setAdding(true)}>Add path group</Button>
        </div>
      )}
    </div>
  );
}
