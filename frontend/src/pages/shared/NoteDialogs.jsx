import React, { useEffect, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { FINDING_SEVERITIES } from "../../api/findings";
import { addNote, fixNote, NOTE_LIMIT } from "../../api/notes";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { Select } from "../../ui/Select";
import { Checkbox } from "../../ui/Checkbox";

function useSending() {
  const [pending, setPending] = useState(false);
  const [refusal, setRefusal] = useState(null);
  async function send(run, onDone) {
    setPending(true);
    setRefusal(null);
    try {
      onDone(await run());
    } catch (error) {
      setRefusal(errorSentence(error));
    } finally {
      setPending(false);
    }
  }
  return { pending, refusal, setRefusal, send };
}

function Refusal({ text }) {
  return text ? (
    <p className="notice notice--error" role="alert">
      {text}
    </p>
  ) : null;
}

function Choice({ id, label, value, onChange, options }) {
  return (
    <div className="field">
      <label className="field__label" htmlFor={id}>
        {label}
      </label>
      <Select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </Select>
    </div>
  );
}

/**
 * Write a note. `subjects` are what it may be about, `{ value, label,
 * shareable }`: `value` as the API takes it (`resource:staging`), `shareable`
 * where it may be kept for other projects. With several the person says which.
 * It belongs to a project; with several `projects` the person says that too.
 * An administrator may keep it for every project at once.
 */
export function WriteNoteDialog({ open, title, subjects, projects, mayKeepForAll, onClose, onWritten }) {
  const client = useApiClient();
  const [text, setText] = useState("");
  const [until, setUntil] = useState("");
  const [aboutValue, setAboutValue] = useState("");
  const [projectId, setProjectId] = useState("");
  const [forAll, setForAll] = useState(false);
  const [textError, setTextError] = useState(null);
  const { pending, refusal, setRefusal, send } = useSending();

  useEffect(() => {
    if (!open) return;
    setText("");
    setUntil("");
    setAboutValue("");
    setProjectId("");
    setForAll(false);
    setTextError(null);
    setRefusal(null);
  }, [open, setRefusal]);

  const chosen = projectId || projects[0]?.id;
  const about = subjects.find((subject) => subject.value === aboutValue) ?? subjects[0];
  const mayShare = mayKeepForAll && about.shareable;

  function submit(event) {
    event.preventDefault();
    if (!text.trim()) {
      setTextError("A note needs its text.");
      return;
    }
    send(() => addNote(client, chosen, { text: text.trim(), about: about.value, until, forEveryProject: mayShare && forAll }), onWritten);
  }

  return (
    <Dialog
      open={open}
      title={title}
      description="One short sentence for whoever works next. It is kept from the start and given to the steps it concerns."
      onClose={onClose}
      busy={pending}
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        <Field
          label="Note"
          hint="Written as “When …, do …”."
          multiline
          required
          maxLength={NOTE_LIMIT}
          value={text}
          error={textError}
          onChange={(event) => {
            setText(event.target.value);
            setTextError(null);
          }}
          data-autofocus
        />
        {subjects.length > 1 ? (
          <Choice id="note-about" label="About" value={about.value} onChange={setAboutValue} options={subjects} />
        ) : null}
        <Field label="Until" hint="Optional: the last day it holds." type="date" value={until} onChange={(event) => setUntil(event.target.value)} />
        {projects.length > 1 ? (
          <Choice
            id="note-project"
            label="Project"
            value={chosen}
            onChange={setProjectId}
            options={projects.map((project) => ({ value: project.id, label: project.name }))}
          />
        ) : null}
        {mayShare ? (
          <label className="choice-list__label">
            <Checkbox checked={forAll} onChange={(event) => setForAll(event.target.checked)} />
            For every project
          </label>
        ) : null}
        <Refusal text={refusal} />
        <div className="dialog__footer">
          <Button variant="ghost" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={pending}>
            {pending ? "Writing…" : "Write the note"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** File a finding from a note: the note then stands until the finding is closed. */
export function FixNoteDialog({ note, onClose, onFixed }) {
  const client = useApiClient();
  const [title, setTitle] = useState("");
  const [severity, setSeverity] = useState("S3");
  const { pending, refusal, setRefusal, send } = useSending();
  const id = note?.id;

  useEffect(() => {
    if (!id) return;
    setTitle("");
    setSeverity("S3");
    setRefusal(null);
  }, [id, setRefusal]);

  function submit(event) {
    event.preventDefault();
    send(() => fixNote(client, note.project_id, note.id, { severity, title: title.trim() }), onFixed);
  }

  return (
    <Dialog
      open={Boolean(note)}
      title={note ? `Make a fix of ${note.note_key}` : "Make a fix"}
      description="Files a finding from this note. The note is kept until the finding is closed."
      onClose={onClose}
      busy={pending}
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        <Field
          label="Title"
          hint="Empty: the note's own text."
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          data-autofocus
        />
        <Choice
          id="note-severity"
          label="Severity"
          value={severity}
          onChange={setSeverity}
          options={FINDING_SEVERITIES.map((value) => ({ value, label: value }))}
        />
        <Refusal text={refusal} />
        <div className="dialog__footer">
          <Button variant="ghost" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={pending}>
            {pending ? "Filing…" : "File the finding"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
