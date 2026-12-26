import React, { useState } from "react";

import { Button } from "../../ui/Button";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { TitleBlock } from "../../ui/TitleBlock";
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
    <>
      <TitleBlock
        title={task.title}
        facts={[
          task.task_key ? { key: "key", value: task.task_key } : null,
          task.task_type ? { key: "type", value: humanize(task.task_type) } : null,
          task.branch_name ? { key: "branch", icon: "branch", value: <Mono>{task.branch_name}</Mono> } : null,
          commit ? { key: "commit", value: <Mono>{commit}</Mono> } : null,
          totals?.files
            ? {
                key: "lines",
                value: (
                  <Figures>
                    <span className="tone-added">+{totals.added}</span> <span className="tone-failed">−{totals.deleted}</span>
                  </Figures>
                ),
              }
            : null,
        ]}
        actions={
          <>
            <Button icon="edit" onClick={() => setEditing(true)}>
              Edit
            </Button>
            <TaskActions task={task} onDone={(name, sentence) => (name === "delete" ? onDeleted(sentence) : onChanged(sentence))} />
          </>
        }
      >
        {labels.length ? (
          <p className="task__labels" title="Labels the project names; one marked unknown is no longer named by it.">
            Labels: {labels.join(", ")}
          </p>
        ) : null}
      </TitleBlock>
      <EditTaskDialog
        open={editing}
        task={task}
        onClose={() => setEditing(false)}
        onSaved={() => {
          setEditing(false);
          onChanged(`Saved ${task.task_key || "the task"}.`);
        }}
      />
    </>
  );
}
