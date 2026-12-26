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
 * Error whose message says what is missing. `children` is the form. With
 * `textOnly` there is no form: the definition does not load, so only its text
 * can be corrected.
 */
export function DefinitionDialog({
  open,
  kind,
  projectId,
  definition,
  copyOf,
  name,
  fields,
  dirty = false,
  existingIds = [],
  onClose,
  onSaved,
  onError = null,
  children,
  className = "dialog--wide",
  textOnly = false,
}) {
  const client = useApiClient();
  const { show } = useToast();
  const isNew = !definition;
  const [asText, setAsText] = useState(false);
  const [text, setText] = useState("");
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [confirmingReset, setConfirmingReset] = useState(false);
  const [pendingAction, setPendingAction] = useState(null);

  useEffect(() => {
    if (!open) return;
    setAsText(textOnly);
    setText(definition?.text ?? "");
    setError(null);
    setConfirmingReset(false);
    setPendingAction(null);
    // Reset only when opening or switching definition, never on background text refreshes while editing.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, definition?.id]);

  const id = isNew ? idFromName(name) : definition.id;
  const textDirty = text !== (definition?.text ?? "");
  const hasUnsaved = asText ? textDirty : Boolean(dirty);

  function requestClose() {
    if (busy) return;
    if (hasUnsaved) {
      setPendingAction("close");
      return;
    }
    onClose();
  }

  function requestToggleMode() {
    if (busy) return;
    if (hasUnsaved) {
      setPendingAction("toggle-mode");
      return;
    }
    setAsText(!asText);
  }

  async function act(request, sentence) {
    setBusy(true);
    setError(null);
    try {
      const result = await request();
      if (sentence) show(sentence);
      onSaved(result);
    } catch (caught) {
      if (asText || !onError?.(caught)) setError(errorSentence(caught));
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
    setError(null);
    try {
      body = { fields: fields() };
    } catch (caught) {
      if (!caught?.handled) setError(caught.message);
      return;
    }
    if (isNew) {
      if (!id) {
        setError(`A ${kind} needs a name that starts with a letter.`);
        return;
      }
      if (existingIds.includes(id)) {
        setError(`A ${kind} named "${name.trim()}" already exists. Choose another name, or edit the existing ${kind}.`);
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
        onClose={requestClose}
        busy={busy}
        className={className}
        footer={
          <>
            <span className="definition__left">
              {origin === "changed" || origin === "own" ? (
                <Button
                  variant="ghost"
                  disabled={busy}
                  onClick={() => setConfirmingReset(true)}
                >
                  {resetLabel}
                </Button>
              ) : null}
              {isNew || textOnly ? null : (
                <Button variant="ghost" disabled={busy} onClick={requestToggleMode}>
                  {asText ? "Edit as a form" : "Edit as text"}
                </Button>
              )}
            </span>
            <Button variant="ghost" disabled={busy} onClick={requestClose}>
              Cancel
            </Button>
            <Button type="submit" variant="primary" form={formId} disabled={busy}>
              {busy ? "Saving…" : "Save"}
            </Button>
          </>
        }
      >
        <form id={formId} className="dialog__body" onSubmit={save} noValidate>
          {(definition?.warnings ?? []).map((warning) => (
            <p key={warning} className="notice">
              <span className="attention">Warning</span>, as last saved: {warning}
            </p>
          ))}
          {asText ? (
            <Field
              label={`The ${kind} as TOML`}
              hint={
                textOnly
                  ? definition?.reason
                  : "Saving as text saves this TOML directly; unsaved changes made in the form are not carried over."
              }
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
      <ConfirmDialog
        open={Boolean(pendingAction)}
        title={
          pendingAction === "close"
            ? "Discard unsaved changes?"
            : asText
              ? "Switch back to the form?"
              : "Switch to TOML text?"
        }
        description={
          pendingAction === "close"
            ? `Your unsaved changes to ${definition?.name || name?.trim() || kind} will be lost.`
            : asText
              ? "Unsaved TOML edits will not appear in the form, and saving the form will overwrite them."
              : "Unsaved form edits are not carried over into the TOML text."
        }
        confirmLabel={pendingAction === "close" ? "Discard changes" : "Switch anyway"}
        cancelLabel="Keep editing"
        danger
        onClose={() => setPendingAction(null)}
        onConfirm={() => {
          const action = pendingAction;
          setPendingAction(null);
          if (action === "close") onClose();
          else setAsText((current) => !current);
        }}
      />
    </>
  );
}
