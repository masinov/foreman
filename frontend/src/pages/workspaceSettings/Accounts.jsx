import React, { useEffect, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { addPerson, disablePerson, enablePerson, listPeople, resetPassword, setAdministrator } from "../../api/people";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { MoreMenu } from "../../ui/Menu";
import { formatDay, formatDayTime } from "../../ui/format";
import { Mono } from "../../ui/Mono";
import { PageHead } from "../../ui/PageHead";
import { Section } from "../../ui/Section";
import { NEAR, Table } from "../../ui/Table";
import { Checkbox } from "../../ui/Checkbox";
import { ConfirmDialog } from "./ConfirmDialog";
import { CopyButton } from "../../ui/CopyButton";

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
      onClose={onClose}
      busy={saving}
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        <Field
          label="Login"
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
          ? `Give it to ${issued.person.name}. This is the only time it is shown.`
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
          <p className="notice">{until ? `It works once, until ${until}.` : "It works once."}</p>
        </div>
      ) : null}
    </Dialog>
  );
}

function stateOf(person) {
  if (person.disabled) {
    const day = formatDay(person.disabled_at);
    return <span className="quiet">{day ? `Disabled ${day}` : "Disabled"}</span>;
  }
  return (
    <>
      {person.is_administrator ? "Administrator" : "Active"}
      {person.has_password ? null : <span className="quiet">, no password yet</span>}
    </>
  );
}

/**
 * People as an administrator sees it: the accounts of this server, the page's one list, and
 * the page's head with the button that adds one. An account is
 * disabled, never deleted, because records name the person for good. The
 * page shows this only to an administrator; the API refuses anyone else.
 */
export function Accounts() {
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
    <>
      <PageHead
        title="People"
        actions={
          <Button icon="plus" onClick={() => setAdding(true)}>
            Add a person
          </Button>
        }
      />
      <Section label="People">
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
              track: NEAR,
              render: (person) => (
                <span className={person.disabled ? "row-name quiet" : "row-name"}>
                  {person.name} <span className="quiet">{person.login}</span>
                </span>
              ),
            },
            { key: "state", header: "State", track: NEAR, className: "secondary", render: stateOf },
            { key: "added", phone: "opened", header: "Added", className: "secondary", render: (person) => formatDay(person.created_at) },
            {
              key: "actions",
              header: <span className="visually-hidden">Actions</span>,
              actions: true,
              render: (person) => {
                const busy = pending === person.id;
                if (person.disabled) {
                  return (
                    <Button
                      disabled={busy}
                      aria-label={`Enable ${person.name}`}
                      onClick={() => change(person, () => enablePerson(client, person.id))}
                    >
                      Enable
                    </Button>
                  );
                }
                return (
                  <span className="row-buttons">
                    <Button
                      disabled={busy}
                      aria-label={`New password link for ${person.name}`}
                      onClick={() => setResetting(person)}
                    >
                      New password link
                    </Button>
                    <MoreMenu
                      label={person.name}
                      triggerLabel={`More for ${person.name}`}
                      disabled={busy}
                      items={[
                        {
                          key: "administrator",
                          label: person.is_administrator ? "Stop being administrator" : "Make administrator",
                          onSelect: () => change(person, () => setAdministrator(client, person.id, !person.is_administrator)),
                        },
                        { key: "disable", label: "Disable", danger: true, divider: true, onSelect: () => setDisabling(person) },
                      ]}
                    />
                  </span>
                );
              },
            },
          ]}
        />
      </Section>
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
        description="They are signed out everywhere and cannot sign in until you enable them again."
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
    </>
  );
}
