import React, { useEffect, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { resetDefinition, saveDefinition } from "../../api/definitions";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Field } from "../../ui/Field";
import { useToast } from "../../ui/Toast";
import { ConfirmDialog } from "../workspaceSettings/ConfirmDialog";
import { idFromName } from "./definitionWords";

/**
 * The frame both editors share: a form or the definition's text, saving,
 * the API's refusal, and going back to what Foreman ships.
 *
 * `definition` is the one being edited, or null for a new one, which starts
 * as a copy of `copyOf`. `fields()` answers the form's fields, or throws an
 * Error whose message says what is missing. `children` is the form.
 */
export function DefinitionDialog({
  open,
  kind,
  projectId,
  definition,
  copyOf,
  name,
  fields,
  onClose,
  onSaved,
  children,
  className = "dialog--wide",
}) {
  const client = useApiClient();
  const { show } = useToast();
  const isNew = !definition;
  const [asText, setAsText] = useState(false);
  const [text, setText] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [confirmingReset, setConfirmingReset] = useState(false);

  useEffect(() => {
    if (!open) return;
    setAsText(false);
    setText(definition?.text ?? "");
    setError(null);
    setConfirmingReset(false);
    // Reset only when opening or switching definition, never on background text refreshes while editing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, definition?.id]);

  const id = isNew ? idFromName(name) : definition.id;

  async function act(request, sentence) {
    setBusy(true);
    setError(null);
    try {
      const result = await request();
      if (sentence) show(sentence);
      onSaved(result);
    } catch (caught) {
      setError(errorSentence(caught));
    } finally {
      setBusy(false);
    }
  }

  function save(event) {
    event.preventDefault();
    if (asText) {
      act(() => saveDefinition(client, projectId, kind, id, { text }), `Saved ${definition?.name || name || kind}.`);
      return;
    }
    let body;
    try {
      body = { fields: fields() };
    } catch (caught) {
      setError(caught.message);
      return;
    }
    if (isNew) {
      if (!id) {
        setError(`A ${kind} needs a name that starts with a letter.`);
        return;
      }
      body.copy_of = copyOf;
    }
    act(() => saveDefinition(client, projectId, kind, id, body), `Saved ${body.fields.name || name || kind}.`);
  }

  const origin = definition?.origin;
  const formId = `${kind}-editor`;
  const resetLabel =
    origin === "changed"
      ? projectId
        ? `Back to the default ${kind}`
        : `Back to the shipped ${kind}`
      : `Remove this ${kind}`;
  const resetDescription =
    origin === "changed"
      ? `Discards this scope's custom changes to ${definition?.name ?? kind} and restores the ${projectId ? "default" : "shipped"} ${kind}.`
      : `Removes ${definition?.name ?? kind} permanently. This cannot be undone.`;

  return (
    <>
      <Dialog
        open={open}
        title={isNew ? `New ${kind}` : definition.name}
        onClose={onClose}
        busy={busy}
        className={className}
        footer={
          <>
            <span className="definition__left">
              {origin === "changed" || origin === "own" ? (
                <Button
                  variant="quiet"
                  disabled={busy}
                  onClick={() => setConfirmingReset(true)}
                >
                  {resetLabel}
                </Button>
              ) : null}
              {isNew ? null : (
                <Button variant="quiet" disabled={busy} onClick={() => setAsText(!asText)}>
                  {asText ? "Edit as a form" : "Edit as text"}
                </Button>
              )}
            </span>
            <Button variant="quiet" disabled={busy} onClick={onClose}>
              Cancel
            </Button>
            <Button type="submit" form={formId} disabled={busy}>
              {busy ? "Saving…" : "Save"}
            </Button>
          </>
        }
      >
        <form id={formId} className="dialog__body" onSubmit={save} noValidate>
          {asText ? (
            <Field
              label={`The ${kind} as TOML`}
              hint="Saving as text saves this TOML directly; unsaved changes made in the form are not carried over."
              multiline
              className="definition__text"
              spellCheck={false}
              value={text}
              onChange={(event) => setText(event.target.value)}
            />
          ) : (
            children
          )}
          {error ? (
            <p className="notice notice--error" role="alert">
              {error}
            </p>
          ) : null}
        </form>
      </Dialog>
      <ConfirmDialog
        open={confirmingReset}
        title={resetLabel}
        description={resetDescription}
        confirmLabel={origin === "own" ? `Remove ${kind}` : `Restore ${kind}`}
        busyLabel={origin === "own" ? "Removing…" : "Restoring…"}
        danger
        onClose={() => setConfirmingReset(false)}
        onConfirm={async () => {
          const result = await resetDefinition(client, projectId, kind, definition.id);
          setConfirmingReset(false);
          show(origin === "own" ? `Removed ${definition.name}.` : `Restored ${definition.name}.`);
          onSaved(result);
        }}
      />
    </>
  );
}
