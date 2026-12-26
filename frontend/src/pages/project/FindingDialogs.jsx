import React, { useEffect, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import {
  acceptFindings,
  correctSeverity,
  FINDING_SEVERITIES,
  markDuplicate,
  MISSED_BY_OPTIONS,
  recordFindingCheck,
  reportFinding,
  setFindingEscape,
} from "../../api/findings";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Disclosure } from "../../ui/Disclosure";
import { Field } from "../../ui/Field";
import { Figures } from "../../ui/Figures";
import { plural } from "../../ui/format";
import { Select } from "../../ui/Select";

function useDialogSubmit() {
  const [pending, setPending] = useState(false);
  const [refusal, setRefusal] = useState(null);

  async function submit(action, onDone) {
    setPending(true);
    setRefusal(null);
    try {
      const result = await action();
      onDone?.(result);
    } catch (error) {
      setRefusal(errorSentence(error));
    } finally {
      setPending(false);
    }
  }

  return { pending, refusal, setRefusal, submit };
}

function Refusal({ text }) {
  if (!text) return null;
  return (
    <p className="notice notice--error" role="alert">
      {text}
    </p>
  );
}

/**
 * Accept one or more undecided findings into one new fix task (FOR-136: never
 * attaches to an existing task).
 */
export function AcceptFindingsDialog({ open, projectId, findings, onClose, onAccepted }) {
  const client = useApiClient();
  const [title, setTitle] = useState("");
  const [labelsText, setLabelsText] = useState("");
  const { pending, refusal, setRefusal, submit } = useDialogSubmit();

  useEffect(() => {
    if (!open) return;
    setTitle("");
    setLabelsText("");
    setRefusal(null);
  }, [open, setRefusal]);

  const keys = findings.map((item) => item.finding_key).join(", ");
  const handleSubmit = (event) => {
    event.preventDefault();
    const labels = labelsText
      .split(",")
      .map((part) => part.trim())
      .filter(Boolean);
    submit(
      () =>
        acceptFindings(client, projectId, {
          findings: findings.map((item) => item.id),
          title: title.trim() || undefined,
          labels: labels.length ? labels : undefined,
        }),
      onAccepted,
    );
  };

  return (
    <Dialog
      open={open}
      title={findings.length > 1 ? `Accept ${findings.length} findings` : `Accept ${keys || "finding"}`}
      description={`Creates one new fix task in the backlog for ${plural(findings.length, "finding")}${keys ? ` (${keys})` : ""}.`}
      onClose={onClose}
      busy={pending}
    >
      <form className="dialog__body" onSubmit={handleSubmit} noValidate>
        <Field
          label="Task title"
          hint="Optional. Leave blank to use Foreman's title from the findings."
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          data-autofocus
        />
        <Field
          label="Labels"
          hint="Optional, comma-separated, e.g. unclear."
          value={labelsText}
          onChange={(event) => setLabelsText(event.target.value)}
        />
        <Refusal text={refusal} />
        <div className="dialog__footer">
          <Button variant="ghost" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={pending || findings.length === 0}>
            {pending ? "Creating task…" : "Create fix task"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Mark one finding as a duplicate of another finding in the same project. */
export function DuplicateFindingDialog({ open, projectId, finding, onClose, onMarked }) {
  const client = useApiClient();
  const [ofRef, setOfRef] = useState("");
  const [fieldError, setFieldError] = useState(null);
  const { pending, refusal, setRefusal, submit } = useDialogSubmit();

  useEffect(() => {
    if (!open) return;
    setOfRef("");
    setFieldError(null);
    setRefusal(null);
  }, [open, setRefusal]);

  const handleSubmit = (event) => {
    event.preventDefault();
    if (!ofRef.trim()) {
      setFieldError("Name the finding it repeats.");
      return;
    }
    submit(
      () => markDuplicate(client, projectId, finding.id, { of: ofRef.trim() }),
      onMarked,
    );
  };

  return (
    <Dialog
      open={open}
      title={finding ? `Mark ${finding.finding_key} duplicate` : "Mark duplicate"}
      description={finding ? `“${finding.title}” takes the state of the finding it repeats.` : undefined}
      onClose={onClose}
      busy={pending}
    >
      <form className="dialog__body" onSubmit={handleSubmit} noValidate>
        <Field
          label="Duplicate of"
          hint="Key or id of the finding it repeats, e.g. FOR-F1."
          value={ofRef}
          error={fieldError}
          required
          onChange={(event) => {
            setOfRef(event.target.value);
            setFieldError(null);
          }}
          data-autofocus
        />
        <Refusal text={refusal} />
        <div className="dialog__footer">
          <Button variant="ghost" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" disabled={pending}>
            {pending ? "Saving…" : "Mark duplicate"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Correct a finding's severity while preserving its reported history. */
export function SeverityDialog({ open, projectId, finding, onClose, onCorrected }) {
  const client = useApiClient();
  const [severity, setSeverity] = useState("S2");
  const { pending, refusal, setRefusal, submit } = useDialogSubmit();

  useEffect(() => {
    if (!open || !finding) return;
    setSeverity(finding.severity || "S2");
    setRefusal(null);
  }, [open, finding, setRefusal]);

  const handleSubmit = (event) => {
    event.preventDefault();
    submit(
      () => correctSeverity(client, projectId, finding.id, { severity }),
      onCorrected,
    );
  };

  return (
    <Dialog
      open={open}
      title={finding ? `Correct severity of ${finding.finding_key}` : "Correct severity"}
      description={finding ? finding.title : undefined}
      onClose={onClose}
      busy={pending}
    >
      <form className="dialog__body" onSubmit={handleSubmit} noValidate>
        <div className="field">
          <label className="field__label" htmlFor="finding-severity-select">
            Severity
          </label>
          <Select
            id="finding-severity-select"
            value={severity}
            onChange={(event) => setSeverity(event.target.value)}
            data-autofocus
          >
            {FINDING_SEVERITIES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </Select>
        </div>
        <Refusal text={refusal} />
        <div className="dialog__footer">
          <Button variant="ghost" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" disabled={pending}>
            {pending ? "Saving…" : "Save severity"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Report a defect found by a person (ADR-0045 section 2). */
export function ReportFindingDialog({ open, projectId, onClose, onReported }) {
  const client = useApiClient();
  const [title, setTitle] = useState("");
  const [severity, setSeverity] = useState("S2");
  const [path, setPath] = useState("");
  const [detail, setDetail] = useState("");
  const [evidence, setEvidence] = useState("");
  const [introducedBy, setIntroducedBy] = useState("");
  const [missedBy, setMissedBy] = useState("");
  const [missingCheck, setMissingCheck] = useState("");
  const [titleError, setTitleError] = useState(null);
  const { pending, refusal, setRefusal, submit } = useDialogSubmit();

  useEffect(() => {
    if (!open) return;
    setTitle("");
    setSeverity("S2");
    setPath("");
    setDetail("");
    setEvidence("");
    setIntroducedBy("");
    setMissedBy("");
    setMissingCheck("");
    setTitleError(null);
    setRefusal(null);
  }, [open, setRefusal]);

  const handleSubmit = (event) => {
    event.preventDefault();
    if (!title.trim()) {
      setTitleError("A finding needs a title.");
      return;
    }
    const body = {
      title: title.trim(),
      severity,
      path: path.trim() || undefined,
      detail: detail.trim() || undefined,
      evidence: evidence.trim() || undefined,
      introduced_by: introducedBy.trim() || undefined,
      missed_by: missedBy || undefined,
      missing_check: missingCheck.trim() || undefined,
    };
    submit(() => reportFinding(client, projectId, body), onReported);
  };

  return (
    <Dialog
      open={open}
      title="Report finding"
      description="Exact repeats are added as sightings on the existing finding."
      onClose={onClose}
      busy={pending}
    >
      <form className="dialog__body" onSubmit={handleSubmit} noValidate>
        <Field
          label="Title"
          value={title}
          error={titleError}
          required
          onChange={(event) => {
            setTitle(event.target.value);
            setTitleError(null);
          }}
          data-autofocus
        />
        <div className="field">
          <label className="field__label" htmlFor="report-finding-severity">
            Severity
          </label>
          <Select
            id="report-finding-severity"
            value={severity}
            onChange={(event) => setSeverity(event.target.value)}
          >
            {FINDING_SEVERITIES.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </Select>
        </div>
        <Field
          label="Path"
          hint="Optional repository path, e.g. foreman/store/findings.py."
          value={path}
          onChange={(event) => setPath(event.target.value)}
        />
        <Field
          label="Detail"
          multiline
          value={detail}
          onChange={(event) => setDetail(event.target.value)}
        />
        <Field
          label="Evidence"
          hint="What was run or read, and what it showed."
          multiline
          value={evidence}
          onChange={(event) => setEvidence(event.target.value)}
        />
        <Disclosure summary="Escape details (optional)">
          <div className="findings__escape-fields">
            <Field
              label="Introduced by"
              hint="Task key that let the defect in, e.g. FOR-12."
              value={introducedBy}
              onChange={(event) => setIntroducedBy(event.target.value)}
            />
            <div className="field">
              <label className="field__label" htmlFor="report-finding-missed-by">
                Missed by
              </label>
              <Select
                id="report-finding-missed-by"
                value={missedBy}
                onChange={(event) => setMissedBy(event.target.value)}
              >
                <option value="">Not set</option>
                {MISSED_BY_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </Select>
            </div>
            <Field
              label="Missing check"
              value={missingCheck}
              onChange={(event) => setMissingCheck(event.target.value)}
            />
          </div>
        </Disclosure>
        <Refusal text={refusal} />
        <div className="dialog__footer">
          <Button variant="ghost" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" variant="primary" disabled={pending}>
            {pending ? "Reporting…" : "Report finding"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Set, update, or clear escape fields on a finding (ADR-0045 section 5). */
export function EscapeDialog({ open, projectId, finding, onClose, onUpdated }) {
  const client = useApiClient();
  const [introducedBy, setIntroducedBy] = useState("");
  const [missedBy, setMissedBy] = useState("");
  const [missingCheck, setMissingCheck] = useState("");
  const { pending, refusal, setRefusal, submit } = useDialogSubmit();

  useEffect(() => {
    if (!open || !finding) return;
    setIntroducedBy(finding.escape?.introduced_by || "");
    setMissedBy(finding.escape?.missed_by || "");
    setMissingCheck(finding.escape?.missing_check || "");
    setRefusal(null);
  }, [open, finding, setRefusal]);

  const handleSubmit = (event) => {
    event.preventDefault();
    const clear = [];
    const body = {};
    if (introducedBy.trim()) body.introduced_by = introducedBy.trim();
    else if (finding?.escape?.introduced_by) clear.push("introduced_by");
    if (missedBy) body.missed_by = missedBy;
    else if (finding?.escape?.missed_by) clear.push("missed_by");
    if (missingCheck.trim()) body.missing_check = missingCheck.trim();
    else if (finding?.escape?.missing_check) clear.push("missing_check");
    if (clear.length) body.clear = clear;
    submit(() => setFindingEscape(client, projectId, finding.id, body), onUpdated);
  };

  return (
    <Dialog
      open={open}
      title={finding ? `Escape log for ${finding.finding_key}` : "Escape log"}
      description={
        finding ? (
          <>
            Name the task that let <Figures quiet>{finding.finding_key}</Figures> in, and the earliest check that missed it.
          </>
        ) : undefined
      }
      onClose={onClose}
      busy={pending}
    >
      <form className="dialog__body" onSubmit={handleSubmit} noValidate>
        <Field
          label="Introduced by"
          hint="Task key or id, e.g. FOR-12. Leave blank to clear."
          value={introducedBy}
          onChange={(event) => setIntroducedBy(event.target.value)}
          data-autofocus
        />
        <div className="field">
          <label className="field__label" htmlFor="escape-missed-by">
            Missed by
          </label>
          <Select
            id="escape-missed-by"
            value={missedBy}
            onChange={(event) => setMissedBy(event.target.value)}
          >
            <option value="">Not set</option>
            {MISSED_BY_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </Select>
        </div>
        <Field
          label="Missing check"
          hint="One sentence describing the check to add."
          value={missingCheck}
          onChange={(event) => setMissingCheck(event.target.value)}
        />
        <Refusal text={refusal} />
        <div className="dialog__footer">
          <Button variant="ghost" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" disabled={pending}>
            {pending ? "Saving…" : "Save escape"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Record how an escape's missing check was added: verified in repo or a person's word. */
export function RecordCheckDialog({ open, projectId, finding, onClose, onRecorded }) {
  const client = useApiClient();
  const [kind, setKind] = useState("verified");
  const [path, setPath] = useState("");
  const [taskRef, setTaskRef] = useState("");
  const [note, setNote] = useState("");
  const { pending, refusal, setRefusal, submit } = useDialogSubmit();

  useEffect(() => {
    if (!open) return;
    setKind(finding?.escape?.check?.kind === "person" ? "person" : "verified");
    setPath(finding?.escape?.check?.path || "");
    setTaskRef(finding?.escape?.check?.task_key || finding?.task?.task_key || "");
    setNote(finding?.escape?.check?.note || "");
    setRefusal(null);
  }, [open, finding, setRefusal]);

  const handleSubmit = (event) => {
    event.preventDefault();
    const body =
      kind === "verified"
        ? { path: path.trim(), task: taskRef.trim() }
        : { note: note.trim() };
    submit(() => recordFindingCheck(client, projectId, finding.id, body), onRecorded);
  };

  return (
    <Dialog
      open={open}
      title={finding ? `Record check for ${finding.finding_key}` : "Record check"}
      description="Close an open escape by naming the check that prevents it."
      onClose={onClose}
      busy={pending}
    >
      <form className="dialog__body" onSubmit={handleSubmit} noValidate>
        <div className="filter-group" role="group" aria-label="Check source">
          <Button
            className="filter-group__option"
            aria-pressed={kind === "verified"}
            onClick={() => setKind("verified")}
          >
            Verified in repo
          </Button>
          <Button
            className="filter-group__option"
            aria-pressed={kind === "person"}
            onClick={() => setKind("person")}
          >
            A person&apos;s word
          </Button>
        </div>
        {kind === "verified" ? (
          <>
            <Field
              label="Check path"
              hint="Repository path added or modified by the task, on the default branch."
              value={path}
              onChange={(event) => setPath(event.target.value)}
              data-autofocus
            />
            <Field
              label="Task that added it"
              hint="Key or id of the merged task, e.g. FOR-21."
              value={taskRef}
              onChange={(event) => setTaskRef(event.target.value)}
            />
          </>
        ) : (
          <Field
            label="Note"
            hint="For a check outside the repository (role, host setting)."
            multiline
            value={note}
            onChange={(event) => setNote(event.target.value)}
            data-autofocus
          />
        )}
        <Refusal text={refusal} />
        <div className="dialog__footer">
          <Button variant="ghost" disabled={pending} onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" disabled={pending}>
            {pending ? "Saving…" : "Record check"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
