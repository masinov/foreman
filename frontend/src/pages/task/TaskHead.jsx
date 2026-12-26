import React, { useState } from "react";

import { Button } from "../../ui/Button";
import { Figures } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Mono } from "../../ui/Mono";
import { humanize, shortSha } from "../../ui/format";
import { EditTaskDialog } from "./EditTaskDialog";
import { TaskActions } from "./TaskActions";

/** The commit the task's branch is at: from its changes, else from its checks. */
export function headCommit(changes, checks) {
  return changes?.head?.sha || checks?.facts?.tests?.head_sha || null;
}

/**
 * Title, its facts (key, type, branch, commit, size of change), Edit and
 * More. The same on all five tabs. `onChanged(sentence)` runs after an edit
 * or an action; `onDeleted()` after the task is gone.
 */
export function TaskHead({ task, changes, checks, onChanged, onDeleted }) {
  const [editing, setEditing] = useState(false);
  const commit = shortSha(headCommit(changes, checks));
  const totals = changes?.totals;
  const unknown = new Set(task.unknown_labels || []);
  const labels = (task.labels || []).map((name) => (unknown.has(name) ? `${name} (unknown)` : name));
  return (
    <div className="task__title-row">
      <div className="task__title">
        <h1 className="page-title">{task.title}</h1>
        <p className="facts task__facts">
          {task.task_key ? <span>{task.task_key}</span> : null}
          {task.task_type ? <span>{humanize(task.task_type)}</span> : null}
          {task.branch_name ? (
            <span className="facts__item">
              <Icon name="branch" />
              <Mono>{task.branch_name}</Mono>
            </span>
          ) : null}
          {commit ? <Mono>{commit}</Mono> : null}
          {totals?.files ? (
            <Figures>
              <span className="tone-added">+{totals.added}</span> <span className="tone-failed">−{totals.deleted}</span>
            </Figures>
          ) : null}
        </p>
        {labels.length ? (
          <p className="task__labels" title="Labels the project names; one marked unknown is no longer named by it.">
            Labels: {labels.join(", ")}
          </p>
        ) : null}
      </div>
      <div className="task__actions">
        <Button onClick={() => setEditing(true)}>Edit</Button>
        <TaskActions task={task} onDone={(name, sentence) => (name === "delete" ? onDeleted(sentence) : onChanged(sentence))} />
      </div>
      <EditTaskDialog
        open={editing}
        task={task}
        onClose={() => setEditing(false)}
        onSaved={() => {
          setEditing(false);
          onChanged(`Saved ${task.task_key || "the task"}.`);
        }}
      />
    </div>
  );
}
