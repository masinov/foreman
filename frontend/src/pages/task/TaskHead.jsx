import React, { useState } from "react";

import { Button } from "../../ui/Button";
import { TitleRow } from "../../ui/PageHead";
import { EditTaskDialog } from "./EditTaskDialog";
import { TaskActions } from "./TaskActions";

/**
 * Title, what may be done, Edit and More; its key is in the top bar and its facts
 * are on its Overview tab. The same on all five tabs. `onChanged(sentence)` runs after an edit
 * or an action; `onDeleted()` after the task is gone.
 */
export function TaskHead({ task, onChanged, onDeleted }) {
  const [editing, setEditing] = useState(false);
  return (
    <>
      <TitleRow
        title={task.title}
        actions={
          <TaskActions task={task} onDone={(name, sentence) => (name === "delete" ? onDeleted(sentence) : onChanged(sentence))}>
            <Button icon="edit" onClick={() => setEditing(true)}>
              Edit
            </Button>
          </TaskActions>
        }
      />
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
