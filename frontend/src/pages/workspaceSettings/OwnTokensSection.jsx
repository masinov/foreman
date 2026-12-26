import React, { useEffect, useState } from "react";

import { createOwnToken, listOwnTokens, revokeOwnToken } from "../../api/access";
import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { useDelayedFlag, useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { formatDay } from "../../ui/format";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { Table } from "../../ui/Table";
import { ConfirmDialog } from "./ConfirmDialog";
import { CopyButton } from "../../ui/CopyButton";

/** How long a token lasts when the person does not say; the server's own default. */
export const DEFAULT_TOKEN_DAYS = 90;
/** The longest a token lasts; the server checks again. */
export const MAX_TOKEN_DAYS = 365;

const KINDS = { personal: "Script", cli: "Command line" };

const DAYS_SENTENCE = `A token lasts from 1 to ${MAX_TOKEN_DAYS} days.`;

/**
 * "revoked", "expired" or "active". The server says whether a token has
 * expired, by its own clock; the dates decide only where it does not.
 */
export function tokenState(token, now = Date.now()) {
  if (token.revoked_at) return "revoked";
  if (typeof token.expired === "boolean") return token.expired ? "expired" : "active";
  const end = token.expires_at ? new Date(token.expires_at).getTime() : Number.NaN;
  return end <= now ? "expired" : "active";
}

function NewOwnTokenDialog({ open, onClose, onCreated }) {
  const client = useApiClient();
  const [name, setName] = useState("");
  const [days, setDays] = useState(String(DEFAULT_TOKEN_DAYS));
  const [errors, setErrors] = useState({});
  const [error, setError] = useState(null);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setName("");
    setDays(String(DEFAULT_TOKEN_DAYS));
    setErrors({});
    setError(null);
  }, [open]);

  async function submit(event) {
    event.preventDefault();
    const wrong = {};
    if (!name.trim()) wrong.name = "A token needs a name.";
    const count = Number(days.trim());
    if (!/^\d+$/.test(days.trim()) || count < 1 || count > MAX_TOKEN_DAYS) wrong.days = DAYS_SENTENCE;
    setErrors(wrong);
    if (Object.keys(wrong).length) return;
    setSaving(true);
    setError(null);
    try {
      onCreated(await createOwnToken(client, { name: name.trim(), expiresInDays: count }));
    } catch (caught) {
      if (caught.field === "name") setErrors({ name: errorSentence(caught) });
      else if (caught.field === "expires_in_days") setErrors({ days: errorSentence(caught) });
      else setError(errorSentence(caught));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog
      open={open}
      title="New token"
      description="A token lets a script act as you. Its secret is shown once, when you create it."
      onClose={onClose}
      busy={saving}
    >
      <form className="dialog__body" onSubmit={submit} noValidate>
        <Field
          label="Name"
          hint="What uses this token, for example nightly-report."
          value={name}
          onChange={(event) => {
            setName(event.target.value);
            setErrors((current) => ({ ...current, name: null }));
          }}
          error={errors.name}
          autoComplete="off"
          required
          data-autofocus
        />
        <Field
          label="Days until it expires"
          hint={`From 1 to ${MAX_TOKEN_DAYS}.`}
          inputMode="numeric"
          value={days}
          onChange={(event) => {
            setDays(event.target.value);
            setErrors((current) => ({ ...current, days: null }));
          }}
          error={errors.days}
          autoComplete="off"
          required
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
function OwnSecretDialog({ token, onClose }) {
  return (
    <Dialog
      open={Boolean(token)}
      title="Copy the token now"
      description={token ? `This is the only time the token ${token.name} is shown. Foreman keeps only a hash of it.` : ""}
      onClose={onClose}
      dismissible={false}
      footer={<Button onClick={onClose}>Done</Button>}
    >
      {token ? (
        <div className="secret">
          <Mono className="secret__value" data-autofocus tabIndex={0}>
            {token.secret}
          </Mono>
          <CopyButton text={token.secret} label="Copy token" />
          <p className="notice">
            A script sends it with every request, in the header <Mono>Authorization: Bearer &lt;token&gt;</Mono>. If it
            is lost, revoke this token and create another.
          </p>
        </div>
      ) : null}
    </Dialog>
  );
}

/** How a token that no longer works ended: "Revoked 5 Nov", "Expired"; "" for one that works. */
function endedWords(token) {
  const state = tokenState(token);
  if (state === "active") return "";
  if (state === "expired") return "Expired";
  const day = formatDay(token.revoked_at);
  return day ? `Revoked ${day}` : "Revoked";
}

/**
 * Your tokens: what acts as the signed-in person without their password. A
 * script's token is made here; a sign-in of the command line (`foreman
 * login`) is listed beside it, and either can be revoked. Every person has
 * this section, and sees only their own.
 */
export function OwnTokensSection() {
  const client = useApiClient();
  const tokens = useResource(["own-tokens"], listOwnTokens);
  const placeholder = useDelayedFlag(tokens.loading && !tokens.data);
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState(null);
  const [revoking, setRevoking] = useState(null);

  return (
    <Section
      beside
      id="own-tokens-title"
      title="Your tokens"
      note="A token acts as you in every project you are in. A script's token cannot decide a gate."
      actions={<Button small icon="plus" onClick={() => setCreating(true)}>New token</Button>}
    >
      {tokens.error ? (
        <p className="notice notice--error" role="alert">
          {tokens.error}
        </p>
      ) : null}
      {tokens.data && tokens.data.length === 0 ? (
        <p className="empty">
          No tokens yet. Create one for a script, or run <Mono>foreman login</Mono> to sign in the command line.
        </p>
      ) : (
        <Table
          caption="Your tokens"
          rows={tokens.data ?? []}
          placeholderRows={placeholder ? 2 : null}
          columns={[
            {
              key: "name",
              header: "Token",
              render: (token) => (
                <span className={tokenState(token) === "active" ? "row-name" : "row-name quiet"}>
                  <span>{token.name}</span>
                  {endedWords(token) ? <span className="quiet"> {endedWords(token)}</span> : null}
                </span>
              ),
            },
            { key: "kind", header: "Kind", className: "secondary", render: (token) => KINDS[token.kind] ?? token.kind },
            { key: "created", phone: "opened", header: "Created", className: "secondary", render: (token) => formatDay(token.created_at) },
            {
              key: "used",
              phone: "opened",
              header: "Last used",
              className: "secondary",
              render: (token) => (token.last_used_at ? formatDay(token.last_used_at) : "Never"),
            },
            { key: "expires", phone: "labelled", header: "Expires", className: "secondary", render: (token) => formatDay(token.expires_at) },
            {
              key: "revoke",
              header: <span className="visually-hidden">Actions</span>,
              actions: true,
              render: (token) =>
                tokenState(token) === "active" ? (
                  <Button small variant="danger" aria-label={`Revoke ${token.name}`} onClick={() => setRevoking(token)}>
                    Revoke
                  </Button>
                ) : null,
            },
          ]}
        />
      )}

      <NewOwnTokenDialog
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(token) => {
          setCreating(false);
          setCreated(token);
          tokens.reload();
        }}
      />
      <OwnSecretDialog token={created} onClose={() => setCreated(null)} />
      <ConfirmDialog
        open={Boolean(revoking)}
        title={revoking ? `Revoke ${revoking.name}?` : "Revoke token"}
        description={
          revoking?.kind === "cli"
            ? "The command line that signed in with it is signed out. Run foreman login there to sign in again. This cannot be undone."
            : "Whatever uses this token stops being able to act as you. This cannot be undone; create another token to replace it."
        }
        confirmLabel="Revoke token"
        busyLabel="Revoking…"
        onClose={() => setRevoking(null)}
        onConfirm={async () => {
          await revokeOwnToken(client, revoking.id);
          setRevoking(null);
          tokens.reload();
        }}
      />
    </Section>
  );
}
