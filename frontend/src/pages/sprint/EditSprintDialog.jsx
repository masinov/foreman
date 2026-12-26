import React, { useEffect, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { updateSprint } from "../../api/sprints";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";

/** Edit a sprint's title and goal. Sends only changed fields and warns on concurrent edits. */
export function EditSprintDialog({ open, sprint, onClose, onSaved }) {
  const client = useApiClient();
  const [title, setTitle] = useState("");
  const [goal, setGoal] = useState("");
  const [baseline, setBaseline] = useState({ title: "", goal: "" });
  const [dirty, setDirty] = useState(() => new Set());
  const [conflicts, setConflicts] = useState(() => new Set());
  const [titleError, setTitleError] = useState(null);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  const serverTitle = sprint.title ?? "";
  const serverGoal = sprint.goal ?? "";

  useEffect(() => {
    if (!open) return;
    setTitle(serverTitle);
    setGoal(serverGoal);
    setBaseline({ title: serverTitle, goal: serverGoal });
    setDirty(new Set());
    setConflicts(new Set());
    setTitleError(null);
    setError(null);
    // Reset only when opening or switching sprint.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, sprint.id]);

  // Merge background refreshes for untouched fields; flag conflicts on edited fields.
  useEffect(() => {
    if (!open) return;
    const nextConflicts = new Set(conflicts);
    if (serverTitle !== baseline.title) {
      if (!dirty.has("title")) setTitle(serverTitle);
      else if (serverTitle !== title) nextConflicts.add("title");
    }
    if (serverGoal !== baseline.goal) {
      if (!dirty.has("goal")) setGoal(serverGoal);
      else if (serverGoal !== goal) nextConflicts.add("goal");
    }
    if (serverTitle !== baseline.title || serverGoal !== baseline.goal) {
      setBaseline({ title: serverTitle, goal: serverGoal });
      setConflicts(nextConflicts);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, serverTitle, serverGoal]);

  function changeField(name, value, setter) {
    setter(value);
    const baseVal = name === "title" ? serverTitle : serverGoal;
    setDirty((prev) => {
      const next = new Set(prev);
      if (value === baseVal) next.delete(name);
      else next.add(name);
      return next;
    });
    setConflicts((prev) => {
      if (!prev.has(name)) return prev;
      const next = new Set(prev);
      next.delete(name);
      return next;
    });
  }

  async function submit(event) {
    event.preventDefault();
    if (!title.trim()) {
      setTitleError("A sprint needs a title.");
      return;
    }
    if (conflicts.size > 0) {
      const names = [...conflicts].join(" and ");
      setConflicts(new Set());
      setError(`The ${names} changed elsewhere while you were editing. Click Save again to overwrite, or Cancel.`);
      return;
    }
    const patch = {};
    if (dirty.has("title") && title.trim() !== serverTitle.trim()) patch.title = title.trim();
    if (dirty.has("goal") && goal.trim() !== serverGoal.trim()) patch.goal = goal.trim();
    if (Object.keys(patch).length === 0) {
      onClose();
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await updateSprint(client, sprint.id, patch);
      onSaved();
    } catch (failure) {
      setError(errorSentence(failure));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} title="Edit sprint" onClose={onClose} busy={saving}>
      <form className="dialog__body" onSubmit={submit} noValidate>
        <Field
          label="Title"
          value={title}
          onChange={(event) => {
            changeField("title", event.target.value, setTitle);
            setTitleError(null);
          }}
          error={titleError}
          required
          data-autofocus
        />
        <Field
          label="Goal"
          hint="Optional. What is true when it is finished."
          multiline
          value={goal}
          onChange={(event) => changeField("goal", event.target.value, setGoal)}
        />
        {error ? (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        ) : null}
        <div className="dialog__footer">
          <Button variant="ghost" disabled={saving} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
