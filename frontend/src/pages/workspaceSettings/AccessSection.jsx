import React, { useEffect, useId, useState } from "react";

import { createToken, getSession, listTokens, revokeToken } from "../../api/access";
import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { canChangeProject, listMembers } from "../../api/people";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { getWorkspace } from "../../api/workspace";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { formatDay } from "../../ui/format";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { Table } from "../../ui/Table";
import { Select } from "../../ui/Select";
import { Checkbox } from "../../ui/Checkbox";
import { ConfirmDialog } from "./ConfirmDialog";
import { CopyButton } from "../../ui/CopyButton";
import { ProjectSelect } from "./ProjectSelect";

function NewTokenDialog({ open, projects, scopes, onClose, onCreated }) {
  const client = useApiClient();
  const responsibleId = useId();
  const [projectId, setProjectId] = useState("");
  // The person the work this token files is the responsibility of; "" is the project's owners.
  const [responsible, setResponsible] = useState("");
  const people = useResource(
    ["project-members", projectId],
    (apiClient, options) => listMembers(apiClient, projectId, options),
    { enabled: open && Boolean(projectId) },
  );
  const members = (people.data?.members ?? []).filter((member) => !member.disabled);
  const [name, setName] = useState("");
  const [chosen, setChosen] = useState([]);
  const [nameError, setNameError] = useState(null);
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setProjectId(projects[0]?.id ?? "");
    setResponsible("");
    setName("");
    setChosen(scopes.includes("intake") ? ["intake"] : scopes.slice(0, 1));
    setNameError(null);
    setError(null);
    // Only when the dialog opens: the lists arriving later must not wipe typing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  // If the dialog opened before projects/scopes finished loading, populate empty defaults once they arrive.
  useEffect(() => {
    if (!open) return;
    if (!projectId && projects.length > 0) setProjectId(projects[0].id);
  }, [open, projectId, projects]);

  useEffect(() => {
    if (!open) return;
    if (chosen.length === 0 && scopes.length > 0) {
      setChosen(scopes.includes("intake") ? ["intake"] : scopes.slice(0, 1));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, scopes.length]);

  async function submit(event) {
    event.preventDefault();
    if (!name.trim()) {
      setNameError("A token needs a name.");
      return;
    }
    if (chosen.length === 0) {
      setError("Choose at least one scope for this token.");
      return;
    }
    const targetProject = projectId || projects[0]?.id || "";
    if (!targetProject) {
      setError("Choose a project for this token.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      // Only a person of the project the token is for: the list may still be another project's.
      const named = members.some((member) => member.person_id === responsible) ? responsible : "";
      onCreated(await createToken(client, targetProject, { name: name.trim(), scopes: chosen, responsible: named }));
    } catch (caught) {
      if (caught.field === "name") setNameError(errorSentence(caught));
      else setError(errorSentence(caught));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog
      open={open}
      title="New token"
      description="A token lets another system file work in one project. Its secret is shown once, when you create it."
      onClose={onClose}
      busy={saving}
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        {projects.length === 0 ? (
          <p className="notice">There are no projects yet. A token belongs to a project.</p>
        ) : (
          <ProjectSelect
            projects={projects}
            value={projectId}
            onChange={(id) => {
              setProjectId(id);
              setResponsible("");
            }}
          />
        )}
        {projectId ? (
          <div className="field">
            <label className="field__label" htmlFor={responsibleId}>
              Responsible person
            </label>
            <Select
              id={responsibleId}
              value={responsible}
              onChange={(event) => setResponsible(event.target.value)}
            >
              <option value="">The project's owners</option>
              {members.map((member) => (
                <option key={member.person_id} value={member.person_id}>
                  {member.name || member.login}
                </option>
              ))}
            </Select>
            <span className="field__hint">Who the work this token files is the responsibility of.</span>
          </div>
        ) : null}
        <Field
          label="Name"
          hint="What holds this token, for example pagerduty or ci. It is recorded on every task the token files."
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            setNameError(null);
          }}
          error={nameError}
          required
          data-autofocus
        />
        <fieldset className="scopes">
          <legend className="field__label">Scopes</legend>
          {scopes.map((scope) => (
            <label key={scope} className="scopes__option">
              <Checkbox
                checked={chosen.includes(scope)}
                onChange={(event) =>
                  setChosen((current) => (event.target.checked ? [...current, scope] : current.filter((s) => s !== scope)))
                }
              />
              <span>{scope}</span>
            </label>
          ))}
        </fieldset>
        {error ? (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        ) : null}
        <div className="dialog__footer">
          <Button variant="ghost" disabled={saving} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" disabled={saving || projects.length === 0}>
            {saving ? "Creating…" : "Create token"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/**
 * The secret of a token just created. It lives in this component's props
 * only: closing the dialog drops it, and nothing stores it.
 */
function SecretDialog({ token, onClose }) {
  return (
    <Dialog
      open={Boolean(token)}
      title="Copy the secret now"
      description={
        token ? `This is the only time the secret of ${token.name} is shown. Foreman keeps only a hash of it.` : ""
      }
      onClose={onClose}
      dismissible={false}
      footer={<Button onClick={onClose}>Done</Button>}
    >
      {token ? (
        <div className="secret">
          <Mono className="secret__value" data-autofocus tabIndex={0}>
            {token.secret}
          </Mono>
          <CopyButton text={token.secret} label="Copy secret" />
          <p className="notice">If it is lost, revoke this token and create another.</p>
        </div>
      ) : null}
    </Dialog>
  );
}

/** Who is signed in on this browser, and where accounts come from. */
function SignedInAs({ session }) {
  return (
    <>
      <p className="settings-block__line">
        You are signed in as {session.name} (<span>{session.login}</span>)
        {session.is_administrator ? <span className="quiet">, an administrator</span> : null}
      </p>
      <p className="settings-block__line">
        Accounts are Foreman's own. An administrator makes one and gives the person a link to set their password.
      </p>
    </>
  );
}

/** Access: who can open this dashboard and act in it. */
export function AccessSection() {
  const client = useApiClient();
  const tokens = useResource(["tokens"], listTokens);
  const session = useResource(["session"], getSession);
  const workspace = useResource(["workspace"], getWorkspace);
  const placeholder = useDelayedFlag(tokens.loading && !tokens.data);
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState(null);
  const [revoking, setRevoking] = useState(null);
  const seen = workspace.data?.projects ?? [];
  // A token is its project's owners' and administrators' to make and revoke
  // (ADR-0050): a member sees it and is offered neither.
  const projects = seen.filter(canChangeProject);
  const readOnly = new Set(seen.filter((project) => !canChangeProject(project)).map((project) => project.id));
  const canCreate = !workspace.data || seen.length === 0 || projects.length > 0;

  return (
    <Section
      beside
      id="access-title"
      title="Access"
      note="Who can open this dashboard, and what other systems file work with."
      actions={canCreate ? <Button small icon="plus" onClick={() => setCreating(true)}>New token</Button> : null}
    >
      {readOnly.size > 0 ? (
        <p className="notice">
          Only an owner of a project or an administrator makes or revokes its tokens. You are a member of{" "}
          {seen
            .filter((project) => readOnly.has(project.id))
            .map((project) => project.name)
            .join(", ")}
          .
        </p>
      ) : null}
      {tokens.error ? (
        <p className="notice notice--error" role="alert">
          {tokens.error}
        </p>
      ) : null}
      {tokens.data && tokens.data.tokens.length === 0 ? (
        <p className="empty">No tokens yet. Create one to let another system file work in a project.</p>
      ) : (
        <Table
          caption="API tokens"
          rows={tokens.data?.tokens ?? []}
          placeholderRows={placeholder ? 2 : null}
          columns={[
            {
              key: "name",
              header: "Access token",
              render: (token) => (
                <span className={token.active ? "row-name" : "row-name quiet"}>
                  <span>{token.name}</span>{" "}
                  <span className="quiet">
                    in {token.project_name}
                    {token.responsible ? `, responsible: ${token.responsible.name || token.responsible.login}` : ""}
                  </span>
                  {token.active ? null : <span className="quiet"> Revoked {formatDay(token.revoked_at)}</span>}
                </span>
              ),
            },
            {
              key: "scopes",
              header: "Scopes",
              className: "secondary",
              render: (token) =>
                token.scopes.map((scope, index) => (
                  <React.Fragment key={scope}>
                    {index > 0 ? ", " : null}
                    <span>{scope}</span>
                  </React.Fragment>
                )),
            },
            { key: "created", phone: "opened", header: "Created", className: "secondary", render: (token) => formatDay(token.created_at) },
            {
              key: "used",
              phone: "labelled",
              header: "Last used",
              className: "secondary",
              render: (token) => (token.last_used_at ? formatDay(token.last_used_at) : "Never"),
            },
            {
              key: "revoke",
              header: <span className="visually-hidden">Actions</span>,
              actions: true,
              render: (token) =>
                !token.active || readOnly.has(token.project_id) ? null : (
                  <Button small variant="danger" aria-label={`Revoke ${token.name}`} onClick={() => setRevoking(token)}>
                    Revoke
                  </Button>
                ),
            },
          ]}
        />
      )}
      {session.data ? <SignedInAs session={session.data} /> : null}
      {session.data?.identity_provider ? (
        <p className="settings-block__line">Identity provider: {session.data.identity_provider.name}</p>
      ) : null}

      <NewTokenDialog
        open={creating}
        projects={projects}
        scopes={tokens.data?.scopes ?? []}
        onClose={() => setCreating(false)}
        onCreated={(token) => {
          setCreating(false);
          setCreated(token);
          tokens.reload();
        }}
      />
      <SecretDialog token={created} onClose={() => setCreated(null)} />
      <ConfirmDialog
        open={Boolean(revoking)}
        title={revoking ? `Revoke ${revoking.name}?` : "Revoke token"}
        description="Whatever uses this token stops being able to file work. This cannot be undone; create another token to replace it."
        confirmLabel="Revoke token"
        busyLabel="Revoking…"
        onClose={() => setRevoking(null)}
        onConfirm={async () => {
          await revokeToken(client, revoking.id);
          setRevoking(null);
          tokens.reload();
        }}
      />
    </Section>
  );
}
