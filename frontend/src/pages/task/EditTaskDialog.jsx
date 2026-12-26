import React, { useEffect, useId, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { TASK_TYPES } from "../../api/backlog";
import { errorSentence } from "../../api/client";
import { listSprintTasks } from "../../api/sprints";
import { updateTask } from "../../api/tasks";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { humanize } from "../../ui/format";
import { Select } from "../../ui/Select";
import { documentsFromText, documentsText } from "../shared/restsOn";
import { WaitsFor } from "../shared/WaitsFor";

// What a task waits for can change only before it starts, and only among
// the tasks of a sprint: the backlog has no run order.
const NOT_STARTED = new Set(["triage", "todo"]);
const OPEN = new Set(["triage", "todo", "in_progress", "blocked"]);

function snapshotOf(task) {
  return {
    title: task.title ?? "",
    taskType: task.task_type ?? TASK_TYPES[0],
    description: task.description ?? "",
    criteria: task.acceptance_criteria ?? "",
    restsOn: documentsText(task.rests_on),
    priority: String(task.priority ?? 0),
    waitsFor: [...(task.depends_on_task_ids ?? [])].sort(),
  };
}

const sameSet = (set, sortedArr) => {
  if (set.size !== sortedArr.length) return false;
  return sortedArr.every((item) => set.has(item));
};

/**
 * Edit a task's title, type, description, acceptance criteria and
 * priority, and, before it starts, the tasks of its sprint it waits for.
 * Sends only changed fields and warns if a field changed elsewhere while editing.
 */
export function EditTaskDialog({ open, task, onClose, onSaved }) {
  const client = useApiClient();
  const typeId = useId();
  const [title, setTitle] = useState("");
  const [taskType, setTaskType] = useState(TASK_TYPES[0]);
  const [description, setDescription] = useState("");
  const [criteria, setCriteria] = useState("");
  const [restsOn, setRestsOn] = useState("");
  const [priority, setPriority] = useState("0");
  const [priorityError, setPriorityError] = useState(null);
  const [waitsFor, setWaitsFor] = useState(() => new Set());
  const [baseline, setBaseline] = useState(() => snapshotOf(task));
  const [dirty, setDirty] = useState(() => new Set());
  const [conflicts, setConflicts] = useState(() => new Set());
  const canWait = !task.in_backlog && Boolean(task.sprint_id) && NOT_STARTED.has(task.status);
  const siblings = useResource(
    ["sprint-tasks", task.sprint_id ?? null],
    (apiClient, options) => listSprintTasks(apiClient, task.sprint_id, options),
    { enabled: open && canWait },
  );
  // Unfinished tasks of the sprint, and whatever it already waits for, so
  // that can be unticked even when it is done.
  const waitedFor = task.depends_on_task_ids ?? [];
  const candidates = (siblings.data ?? []).filter(
    (other) => other.id !== task.id && (OPEN.has(other.status) || waitedFor.includes(other.id)),
  );
  const [titleError, setTitleError] = useState(null);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  const server = snapshotOf(task);
  const serverKey = JSON.stringify(server);

  useEffect(() => {
    if (!open) return;
    setTitle(server.title);
    setTaskType(server.taskType);
    setDescription(server.description);
    setCriteria(server.criteria);
    setRestsOn(server.restsOn);
    setPriority(server.priority);
    setWaitsFor(new Set(server.waitsFor));
    setBaseline(server);
    setDirty(new Set());
    setConflicts(new Set());
    setTitleError(null);
    setPriorityError(null);
    setError(null);
    // Reset only when opening or switching task.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, task.id]);

  // Merge background refreshes into untouched fields; flag conflicts on edited fields.
  useEffect(() => {
    if (!open) return;
    if (serverKey === JSON.stringify(baseline)) return;
    const nextConflicts = new Set(conflicts);
    const sync = (field, currentVal, setter) => {
      if (server[field] !== baseline[field]) {
        if (!dirty.has(field)) setter(server[field]);
        else if (server[field] !== currentVal) nextConflicts.add(field);
      }
    };
    sync("title", title, setTitle);
    sync("taskType", taskType, setTaskType);
    sync("description", description, setDescription);
    sync("criteria", criteria, setCriteria);
    sync("restsOn", restsOn, setRestsOn);
    sync("priority", priority, setPriority);
    if (JSON.stringify(server.waitsFor) !== JSON.stringify(baseline.waitsFor)) {
      if (!dirty.has("waitsFor")) setWaitsFor(new Set(server.waitsFor));
      else if (!sameSet(waitsFor, server.waitsFor)) nextConflicts.add("waitsFor");
    }
    setBaseline(server);
    setConflicts(nextConflicts);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, serverKey]);

  function markField(field, isClean) {
    setDirty((prev) => {
      const next = new Set(prev);
      if (isClean) next.delete(field);
      else next.add(field);
      return next;
    });
    setConflicts((prev) => {
      if (!prev.has(field)) return prev;
      const next = new Set(prev);
      next.delete(field);
      return next;
    });
  }

  async function submit(event) {
    event.preventDefault();
    if (!title.trim()) {
      setTitleError("A task needs a title.");
      return;
    }
    const priorityNumber = priority.trim() === "" ? 0 : Number(priority);
    if (!Number.isInteger(priorityNumber)) {
      setPriorityError("A whole number. Higher goes first.");
      return;
    }
    if (conflicts.size > 0) {
      const names = [...conflicts].join(", ");
      setConflicts(new Set());
      setError(`Changed elsewhere while you were editing (${names}). Click Save again to overwrite, or Cancel.`);
      return;
    }
    const fields = {};
    if (dirty.has("title") && title.trim() !== server.title.trim()) fields.title = title.trim();
    if (dirty.has("taskType") && taskType !== server.taskType) fields.taskType = taskType;
    if (dirty.has("description") && description.trim() !== server.description.trim()) fields.description = description.trim();
    if (dirty.has("criteria") && criteria.trim() !== server.criteria.trim()) fields.acceptanceCriteria = criteria.trim();
    if (dirty.has("restsOn") && restsOn.trim() !== server.restsOn.trim()) fields.restsOn = documentsFromText(restsOn);
    if (dirty.has("priority") && priorityNumber !== Number(server.priority)) fields.priority = priorityNumber;
    if (canWait && dirty.has("waitsFor") && !sameSet(waitsFor, server.waitsFor)) fields.dependsOn = [...waitsFor];
    if (Object.keys(fields).length === 0) {
      onClose();
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await updateTask(client, task.id, fields);
      onSaved();
    } catch (caught) {
      setError(errorSentence(caught));
    } finally {
      setSaving(false);
    }
  }

  const types = TASK_TYPES.includes(taskType) ? TASK_TYPES : [taskType, ...TASK_TYPES];
  const live = task.status === "in_progress" || task.status === "blocked";
  return (
    <Dialog
      open={open}
      title="Edit task"
      description={live ? "The change is recorded, and the next agent step reads it." : undefined}
      onClose={onClose}
      busy={saving}
      className="dialog--wide"
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        <Field
          label="Title"
          value={title}
          onChange={(event) => {
            const val = event.target.value;
            setTitle(val);
            markField("title", val === server.title);
            setTitleError(null);
          }}
          error={titleError}
          required
          data-autofocus
        />
        <div className="field">
          <label className="field__label" htmlFor={typeId}>
            Type
          </label>
          <Select
            id={typeId}
            value={taskType}
            onChange={(event) => {
              const val = event.target.value;
              setTaskType(val);
              markField("taskType", val === server.taskType);
            }}
          >
            {types.map((type) => (
              <option key={type} value={type}>
                {humanize(type)}
              </option>
            ))}
          </Select>
        </div>
        <Field
          label="Description"
          multiline
          value={description}
          onChange={(event) => {
            const val = event.target.value;
            setDescription(val);
            markField("description", val === server.description);
          }}
        />
        <Field
          label="Acceptance criteria"
          hint="One per line."
          multiline
          value={criteria}
          onChange={(event) => {
            const val = event.target.value;
            setCriteria(val);
            markField("criteria", val === server.criteria);
          }}
        />
        <Field
          label="Documents it rests on"
          hint="One per line: a path in the repository, or path#heading (path #heading when the path has a #). A new one must be on the default branch. One already named keeps its commit, also when its heading changes; Mark as read, beside a changed one, stamps the commit now."
          multiline
          value={restsOn}
          onChange={(event) => {
            const val = event.target.value;
            setRestsOn(val);
            markField("restsOn", val === server.restsOn);
          }}
        />
        <Field
          label="Priority"
          hint="Higher goes first. 0 is the default."
          inputMode="numeric"
          value={priority}
          onChange={(event) => {
            const val = event.target.value;
            setPriority(val);
            markField("priority", val === server.priority);
            setPriorityError(null);
          }}
          error={priorityError}
        />
        {canWait ? (
          <WaitsFor
            candidates={candidates}
            value={waitsFor}
            onChange={(nextSet) => {
              setWaitsFor(nextSet);
              markField("waitsFor", sameSet(nextSet, server.waitsFor));
            }}
          />
        ) : null}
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
