import React, { useEffect, useId, useState } from "react";

import { getSession } from "../../api/access";
import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { canChangeProject, listMembers, PROJECT_ROLES } from "../../api/people";
import { setTaskResponsible } from "../../api/tasks";
import { useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Mono } from "../../ui/Mono";

const OWNERS = "The project's owners";

/** An owner or administrator names anyone of the project, or nobody. */
function ChangeDialog({ open, task, onClose, onSaved }) {
  const client = useApiClient();
  const id = useId();
  const current = task.responsible?.id ?? "";
  const [value, setValue] = useState(current);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);
  const people = useResource(
    ["project-members", task.project_id],
    (apiClient, options) => listMembers(apiClient, task.project_id, options),
    { enabled: open },
  );
  const members = (people.data?.members ?? []).filter((member) => !member.disabled || member.person_id === current);
  // Whoever it is now stays in the list, even if they have left the project since.
  const listed = !current || members.some((member) => member.person_id === current);

  useEffect(() => {
    if (!open) return;
    setValue(current);
    setError(null);
    // Only when the dialog opens: a background reload must not undo a choice.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, task.id]);

  async function submit(event) {
    event.preventDefault();
    if (value === current) {
      onClose();
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await setTaskResponsible(client, task.id, value || null);
      onSaved();
    } catch (caught) {
      setError(errorSentence(caught));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog
      open={open}
      title="Responsible person"
      description="Who this task is the responsibility of. With nobody named, it is the project's owners'."
      onClose={onClose}
      busy={saving}
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        <div className="field">
          <label className="field__label" htmlFor={id}>
            Responsible person
          </label>
          <select
            id={id}
            className="field__input"
            value={value}
            onChange={(event) => {
              setValue(event.target.value);
              setError(null);
            }}
            data-autofocus
          >
            <option value="">{OWNERS}</option>
            {listed ? null : <option value={current}>{task.responsible.name || task.responsible.login}</option>}
            {members.map((member) => (
              <option key={member.person_id} value={member.person_id}>
                {member.name || member.login}
              </option>
            ))}
          </select>
        </div>
        {error || people.error ? (
          <p className="notice notice--error" role="alert">
            {error || people.error}
          </p>
        ) : null}
        <div className="dialog__footer">
          <Button variant="quiet" disabled={saving} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/**
 * Who a task is the responsibility of: a person, or nobody, which means the
 * project's owners. An owner or administrator of the project names anyone of
 * it; a member only gives up a task that is their own; anyone else reads it.
 * The API refuses the rest either way: this is so the page does not offer
 * what would be refused.
 */
export function Responsible({ task, onChanged }) {
  const client = useApiClient();
  const workspace = useResource(["workspace"], getWorkspace);
  const session = useResource(["session"], getSession);
  const [changing, setChanging] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const [error, setError] = useState(null);
  const person = task.responsible ?? null;
  const project = workspace.data?.projects?.find((entry) => entry.id === task.project_id) ?? null;
  const names = Boolean(project) && canChangeProject(project);
  const own =
    project?.your_role === PROJECT_ROLES.member && Boolean(person) && session.data?.person_id === person.id;

  async function leave() {
    setLeaving(true);
    setError(null);
    try {
      await setTaskResponsible(client, task.id, null);
      onChanged("This task is now the project's owners'.");
    } catch (caught) {
      setError(errorSentence(caught));
    } finally {
      setLeaving(false);
    }
  }

  return (
    <>
      {person ? (
        <>
          {person.name || person.login}
          {person.name && person.login ? (
            <span className="secondary">
              {" "}
              · <Mono>{person.login}</Mono>
            </span>
          ) : null}
        </>
      ) : (
        OWNERS
      )}{" "}
      {names ? (
        <Button inRow onClick={() => setChanging(true)} aria-label="Change the responsible person">
          Change
        </Button>
      ) : own ? (
        <Button inRow disabled={leaving} onClick={leave}>
          {leaving ? "Leaving…" : "Leave it to the owners"}
        </Button>
      ) : null}
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      {names ? (
        <ChangeDialog
          open={changing}
          task={task}
          onClose={() => setChanging(false)}
          onSaved={() => {
            setChanging(false);
            onChanged("Saved.");
          }}
        />
      ) : null}
    </>
  );
}
