import React, { useEffect, useId, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { addMember, listMembers, PROJECT_ROLES, removeMember, setMemberRole } from "../../api/people";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { formatDay, humanize } from "../../ui/format";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Table } from "../../ui/Table";
import { ConfirmDialog } from "../workspaceSettings/ConfirmDialog";

// What each role may do, in the words of ADR-0050 section 2.
const ROLE_HINT =
  "A member works on the project's tasks and sprints. An owner also changes its settings and its people, and approves any task's merge.";

function AddMemberDialog({ open, projectId, roles, onClose, onAdded }) {
  const client = useApiClient();
  const roleId = useId();
  const [login, setLogin] = useState("");
  const [role, setRole] = useState(PROJECT_ROLES.member);
  const [loginError, setLoginError] = useState(null);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setLogin("");
    setRole(PROJECT_ROLES.member);
    setLoginError(null);
    setError(null);
  }, [open]);

  async function submit(event) {
    event.preventDefault();
    if (!login.trim()) {
      setLoginError("Say who, by their login.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await addMember(client, projectId, { login: login.trim(), role });
      onAdded();
    } catch (caught) {
      if (caught.field === "login") setLoginError(errorSentence(caught));
      else setError(errorSentence(caught));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog
      open={open}
      title="Add a person"
      description="They see this project and can work in it. They need an account first: an administrator makes one in workspace settings."
      onClose={onClose}
      busy={saving}
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        <Field
          label="Login"
          hint="What they sign in with, for example ana."
          value={login}
          onChange={(event) => {
            setLogin(event.target.value);
            setLoginError(null);
          }}
          error={loginError}
          autoComplete="off"
          required
          data-autofocus
        />
        <div className="field">
          <label className="field__label" htmlFor={roleId}>
            Role
          </label>
          <select id={roleId} className="field__input" value={role} onChange={(event) => setRole(event.target.value)}>
            {roles.map((option) => (
              <option key={option} value={option}>
                {humanize(option)}
              </option>
            ))}
          </select>
          <span className="field__hint">{ROLE_HINT}</span>
        </div>
        {error ? (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        ) : null}
        <div className="dialog__footer">
          <Button variant="quiet" disabled={saving} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" disabled={saving}>
            {saving ? "Adding…" : "Add person"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/**
 * /dashboard/projects/{id}/settings/people: the project's owners and members
 * (ADR-0050 section 2). An owner or an administrator adds a person, changes
 * what they are and removes them; a member reads the list. A refusal (the
 * only owner cannot leave) is the API's sentence.
 */
export function PeopleTab({ projectId }) {
  const client = useApiClient();
  const list = useResource(["project-members", projectId], (apiClient, options) =>
    listMembers(apiClient, projectId, options),
  );
  const placeholder = useDelayedFlag(list.loading && !list.data);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState(null);
  const [pending, setPending] = useState(null);
  const [refusal, setRefusal] = useState(null);

  const data = list.data;
  const canManage = Boolean(data?.canManage);
  const roles = data?.roles?.length ? data.roles : [PROJECT_ROLES.owner, PROJECT_ROLES.member];

  async function changeRole(member, role) {
    setPending(member.person_id);
    setRefusal(null);
    try {
      await setMemberRole(client, projectId, member.person_id, role);
    } catch (caught) {
      setRefusal(errorSentence(caught));
    } finally {
      setPending(null);
      // Also after a refusal: the choice goes back to what the server holds.
      list.reload();
    }
  }

  const columns = [
    {
      key: "person",
      header: "Person",
      render: (member) => (
        <span className={member.disabled ? "settings-block__revoked" : undefined}>
          {member.name}
          <span className="settings-block__aside">
            {" "}
            · <Mono>{member.login}</Mono>
            {member.disabled ? " · disabled" : null}
          </span>
        </span>
      ),
    },
    {
      key: "role",
      header: "Role",
      render: (member) =>
        canManage ? (
          <select
            className="field__input"
            aria-label={`Role of ${member.name}`}
            value={member.role}
            disabled={pending === member.person_id}
            onChange={(event) => changeRole(member, event.target.value)}
          >
            {roles.map((option) => (
              <option key={option} value={option}>
                {humanize(option)}
              </option>
            ))}
          </select>
        ) : (
          humanize(member.role)
        ),
    },
    { key: "added", header: "Added", render: (member) => formatDay(member.added_at) },
  ];
  if (canManage) {
    columns.push({
      key: "remove",
      header: <span className="visually-hidden">Actions</span>,
      className: "settings-block__action",
      render: (member) => (
        <Button
          inRow
          disabled={pending === member.person_id}
          aria-label={`Remove ${member.name}`}
          onClick={() => setRemoving(member)}
        >
          Remove
        </Button>
      ),
    });
  }

  return (
    <section className="settings-section" aria-labelledby="project-people">
      <SectionHeading
        id="project-people"
        title="People"
        count={data ? data.members.length : undefined}
        actions={canManage ? <Button onClick={() => setAdding(true)}>Add a person</Button> : null}
      />
      {list.error ? (
        <p className="notice notice--error" role="alert">
          {list.error}
        </p>
      ) : null}
      {data && !canManage ? (
        <p className="notice">Only an owner of this project or an administrator changes who is in it.</p>
      ) : null}
      {refusal ? (
        <p className="notice notice--error" role="alert">
          {refusal}
        </p>
      ) : null}
      {data && data.members.length === 0 ? (
        <p className="empty">Nobody is in this project yet.</p>
      ) : (
        <Table
          caption="People in this project"
          rows={data?.members ?? []}
          rowKey={(member) => member.person_id}
          placeholderRows={placeholder ? 2 : null}
          columns={columns}
        />
      )}
      {data ? <p className="notice">{ROLE_HINT} Administrators see and change every project.</p> : null}

      <AddMemberDialog
        open={adding}
        projectId={projectId}
        roles={roles}
        onClose={() => setAdding(false)}
        onAdded={() => {
          setAdding(false);
          setRefusal(null);
          list.reload();
        }}
      />
      <ConfirmDialog
        open={Boolean(removing)}
        title={removing ? `Remove ${removing.name} from this project?` : "Remove person"}
        description="They stop seeing this project. Their account stays, and their name stays on what they did here."
        confirmLabel="Remove"
        busyLabel="Removing…"
        onClose={() => setRemoving(null)}
        onConfirm={async () => {
          await removeMember(client, projectId, removing.person_id);
          setRemoving(null);
          setRefusal(null);
          list.reload();
        }}
      />
    </section>
  );
}
