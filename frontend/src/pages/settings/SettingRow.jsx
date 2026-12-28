import React, { useId } from "react";

import { Section } from "../../ui/Section";

/**
 * One row of a settings section: what it is called at the left, the control
 * at the right, and the API's refusal under the control it is about. A name
 * says what a field does; a `hint`, under the control, is only for what would
 * otherwise be got wrong (docs/design/look/README.md, "The second round").
 * `children(controlProps)` renders the control; the props tie it to the label,
 * the hint and the error. `group` is for a row whose control is not one
 * input (the label is then plain text). `spoken` describes the control to who
 * does not see it: what a placeholder or a unit inside the field shows.
 */
export function SettingRow({ label, hint, spoken, error, group = false, children }) {
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const spokenId = `${id}-spoken`;
  const describedBy = [spoken ? spokenId : null, hint ? hintId : null, error ? errorId : null].filter(Boolean).join(" ") || undefined;
  return (
    <div className="setting-row">
      <dt className="setting-row__label">{group ? label : <label htmlFor={id}>{label}</label>}</dt>
      <dd className="setting-row__value">
        <div className="setting-row__control">
          {children({ id, "aria-describedby": describedBy, "aria-invalid": error ? "true" : undefined })}
          {spoken ? (
            <span className="visually-hidden" id={spokenId}>
              {spoken}
            </span>
          ) : null}
          {hint ? (
            <span className="setting-row__hint" id={hintId}>
              {hint}
            </span>
          ) : null}
        </div>
        {error ? (
          <p className="setting-row__error" id={errorId} role="alert">
            {error}
          </p>
        ) : null}
      </dd>
    </div>
  );
}

/** A row that cannot be changed here: the value, as text. */
export function ReadOnlyRow({ label, children }) {
  return (
    <div className="setting-row">
      <dt className="setting-row__label">{label}</dt>
      <dd className="setting-row__value">
        <div className="setting-row__control">
          <div className="setting-row__text">{children}</div>
        </div>
      </dd>
    </div>
  );
}

/** Two columns of groups, or of one group's rows, with a line between them; one under the other where there is no room. */
export function SettingsColumns({ children }) {
  return (
    <div className="settings-columns">
      {React.Children.map(children, (column) => (
        <div className="settings-columns__column">{column}</div>
      ))}
    </div>
  );
}

/** A group of settings: its band, and a row for each. `columns` are the rows of a group as wide as the page, in two halves; `error` is why they could not be read. */
export function SettingsSection({ id, title, actions, error = null, columns = null, children }) {
  const rows = (each, key) => (
    <dl key={key} className="settings-section__rows">
      {each}
    </dl>
  );
  return (
    <Section id={id} title={title} actions={actions}>
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      {columns ? <SettingsColumns>{columns.map(rows)}</SettingsColumns> : rows(children)}
    </Section>
  );
}
