import React, { useId } from "react";
import { Select } from "../../ui/Select";

/** A labelled choice of project for a dialog; `projects` are the workspace's. */
export function ProjectSelect({ projects, value, onChange, label = "Project", hint }) {
  const id = useId();
  return (
    <div className="field">
      <label className="field__label" htmlFor={id}>
        {label}
      </label>
      <Select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
        {projects.map((project) => (
          <option key={project.id} value={project.id}>
            {project.name}
          </option>
        ))}
      </Select>
      {hint ? <span className="field__hint">{hint}</span> : null}
    </div>
  );
}
