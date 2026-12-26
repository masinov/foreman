import React, { useEffect, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { addPerson, disablePerson, enablePerson, listPeople, resetPassword, setAdministrator } from "../../api/people";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { formatDay, formatDayTime } from "../../ui/format";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Table } from "../../ui/Table";
import { Checkbox } from "../../ui/Checkbox";
import { ConfirmDialog } from "./ConfirmDialog";
import { CopyButton } from "./CopyButton";

function AddPersonDialog({ open, onClose, onAdded }) {
  const client = useApiClient();
  const [login, setLogin] = useState("");
  const [name, setName] = useState("");
  const [administrator, setAdministratorChecked] = useState(false);
  const [errors, setErrors] = useState({});
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setLogin("");
    setName("");
    setAdministratorChecked(false);
    setErrors({});
    setError(null);
  }, [open]);

  async function submit(event) {
    event.preventDefault();
    const missing = {};
    if (!login.trim()) missing.login = "A person needs a login.";
    if (!name.trim()) missing.name = "A person needs a name.";
    setErrors(missing);
    if (Object.keys(missing).length) return;
    setSaving(true);
    setError(null);
    try {
      onAdded(await addPerson(client, { login: login.trim(), name: name.trim(), isAdministrator: administrator }));
    } catch (caught) {
      if (caught.field === "login" || caught.field === "name") setErrors({ [caught.field]: errorSentence(caught) });
      else setError(errorSentence(caught));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog
      open={open}
      title="Add a person"
      description="They get a link to set their own password. They see no project until someone adds them to one."
      onClose={onClose}
      busy={saving}
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        <Field
          label="Login"
          hint="What they type to sign in, for example ana."
          value={login}
          onChange={(event) => {
            setLogin(event.target.value);
            setErrors((current) => ({ ...current, login: null }));
          }}
          error={errors.login}
          autoComplete="off"
          required
          data-autofocus
        />
        <Field
          label="Name"
          hint="How Foreman shows them, for example Ana Example."
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            setErrors((current) => ({ ...current, name: null }));
          }}
          error={errors.name}
          autoComplete="off"
          required
        />
        <label className="scopes__option">
          <Checkbox
            checked={administrator}
            onChange={(event) => setAdministratorChecked(event.target.checked)}
          />
          Administrator: sees every project and manages accounts
        </label>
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
            {saving ? "Adding…" : "Add person"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/**
 * The link a person sets their password with, just made. It lives in this
 * component's props only: closing the dialog drops it, and nothing stores it.
 */
function LinkDialog({ issued, onClose }) {
  const link = issued ? `${window.location.origin}${issued.link_path}` : "";
  const until = issued ? formatDayTime(issued.expires_at) : "";
  return (
    <Dialog
      open={Boolean(issued)}
      title="Copy the link now"
      description={
        issued
          ? `Give this link to ${issued.person.name}: it is where they set their password. This is the only time it is shown. Foreman does not store it.`
          : ""
      }
      onClose={onClose}
      dismissible={false}
      footer={<Button onClick={onClose}>Done</Button>}
    >
      {issued ? (
        <div className="secret">
          <Mono className="secret__value" data-autofocus tabIndex={0}>
            {link}
          </Mono>
          <CopyButton text={link} label="Copy link" />
          <p className="notice">
            {until ? `It works once, until ${until}.` : "It works once."} If it is lost or runs out, make a new
            password link for them.
          </p>
        </div>
      ) : null}
    </Dialog>
  );
}

function stateOf(person) {
  if (person.disabled) {
    const day = formatDay(person.disabled_at);
    return <span className="settings-block__revoked">{day ? `Disabled ${day}` : "Disabled"}</span>;
  }
  return (
    <>
      {person.is_administrator ? "Administrator" : "Active"}
      {person.has_password ? null : <span className="settings-block__aside"> · No password yet</span>}
    </>
  );
}

/**
 * People: the accounts of this server, for an administrator. An account is
 * disabled, never deleted, because records name the person for good. The
 * page shows this section only to an administrator; the API refuses anyone
 * else.
 */
export function PeopleSection() {
  const client = useApiClient();
  const people = useResource(["people"], listPeople);
  const placeholder = useDelayedFlag(people.loading && !people.data);
  const [adding, setAdding] = useState(false);
  const [issued, setIssued] = useState(null);
  const [resetting, setResetting] = useState(null);
  const [disabling, setDisabling] = useState(null);
  const [pending, setPending] = useState(null);
  const [refusal, setRefusal] = useState(null);

  // Enable, and making or unmaking an administrator, are undone with one
  // click, so they are not asked about first. A refusal is the API's sentence.
  async function change(person, call) {
    setPending(person.id);
    setRefusal(null);
    try {
      await call();
      people.reload();
    } catch (caught) {
      setRefusal(errorSentence(caught));
    } finally {
      setPending(null);
    }
  }

  return (
    <section className="settings-block" aria-labelledby="people-title">
      <SectionHeading
        id="people-title"
        title="Accounts"
        actions={<Button onClick={() => setAdding(true)}>Add a person</Button>}
      />
      {people.error ? (
        <p className="notice notice--error" role="alert">
          {people.error}
        </p>
      ) : null}
      {refusal ? (
        <p className="notice notice--error" role="alert">
          {refusal}
        </p>
      ) : null}
      <Table
        caption="People"
        rows={people.data ?? []}
        placeholderRows={placeholder ? 2 : null}
        columns={[
          {
            key: "person",
            header: "Person",
            render: (person) => (
              <span className={person.disabled ? "settings-block__revoked" : undefined}>
                {person.name}
                <span className="settings-block__aside">
                  {" "}
                  · <span>{person.login}</span>
                </span>
              </span>
            ),
          },
          { key: "state", header: "State", render: stateOf },
          { key: "added", header: "Added", render: (person) => formatDay(person.created_at) },
          {
            key: "actions",
            header: <span className="visually-hidden">Actions</span>,
            className: "settings-block__action",
            render: (person) => {
              const busy = pending === person.id;
              if (person.disabled) {
                return (
                  <Button
                    small
                    disabled={busy}
                    aria-label={`Enable ${person.name}`}
                    onClick={() => change(person, () => enablePerson(client, person.id))}
                  >
                    Enable
                  </Button>
                );
              }
              return (
                <>
                  <Button
                    small
                    variant="ghost"
                    disabled={busy}
                    aria-label={`New password link for ${person.name}`}
                    onClick={() => setResetting(person)}
                  >
                    New password link
                  </Button>
                  <Button
                    small
                    variant="ghost"
                    disabled={busy}
                    aria-label={
                      person.is_administrator
                        ? `Stop ${person.name} being an administrator`
                        : `Make ${person.name} an administrator`
                    }
                    onClick={() => change(person, () => setAdministrator(client, person.id, !person.is_administrator))}
                  >
                    {person.is_administrator ? "Stop being administrator" : "Make administrator"}
                  </Button>
                  <Button small disabled={busy} aria-label={`Disable ${person.name}`} onClick={() => setDisabling(person)}>
                    Disable
                  </Button>
                </>
              );
            },
          },
        ]}
      />

      <AddPersonDialog
        open={adding}
        onClose={() => setAdding(false)}
        onAdded={(result) => {
          setAdding(false);
          setRefusal(null);
          setIssued(result);
          people.reload();
        }}
      />
      <LinkDialog issued={issued} onClose={() => setIssued(null)} />
      <ConfirmDialog
        open={Boolean(resetting)}
        title={resetting ? `Make a new password link for ${resetting.name}?` : "New password link"}
        description="They are signed out everywhere. The password they have keeps working until the link is used."
        confirmLabel="Make the link"
        busyLabel="Making the link…"
        danger={false}
        onClose={() => setResetting(null)}
        onConfirm={async () => {
          const result = await resetPassword(client, resetting.id);
          setResetting(null);
          setRefusal(null);
          setIssued(result);
          people.reload();
        }}
      />
      <ConfirmDialog
        open={Boolean(disabling)}
        title={disabling ? `Disable ${disabling.name}?` : "Disable person"}
        description="They can no longer sign in, and they are signed out everywhere. Their name stays on what they did. You can enable them again."
        confirmLabel="Disable"
        busyLabel="Disabling…"
        onClose={() => setDisabling(null)}
        onConfirm={async () => {
          await disablePerson(client, disabling.id);
          setDisabling(null);
          setRefusal(null);
          people.reload();
        }}
      />
    </section>
  );
}
