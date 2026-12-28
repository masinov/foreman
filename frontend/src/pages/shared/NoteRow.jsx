import React from "react";

import { NOTE_STATES } from "../../api/notes";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { formatDay, humanize } from "../../ui/format";
import { Figures } from "../../ui/Figures";
import { Status } from "../../ui/Status";
import { givenWords, lastDay, noteState, writerWords } from "./noteWords";

/**
 * What is known of a note, under its text: its state in its colour, then,
 * quiet, who, where, how long and for whom. In a list with
 * columns for what it is about, who and when (`inColumns`) it says the rest;
 * one that was only reported is then in the list of those to decide, which
 * says its state.
 */
export function NoteFacts({ note, reach = "", waits = false, inColumns = false }) {
  const by = note.written_by ?? {};
  const wrong = note.reported_wrong;
  const task = by.task_key ? (
    <>
      {" in "}
      {by.task_id ? (
        <Link className="row-link" href={paths.task(by.task_id)}>
          <Figures>{by.task_key}</Figures>
        </Link>
      ) : (
        <Figures>{by.task_key}</Figures>
      )}
    </>
  ) : null;
  const facts = [
    inColumns && note.state === NOTE_STATES.reported ? null : (
      <Status key="state" tone={waits ? "attention" : "idle"}>
        {noteState(note).text}
      </Status>
    ),
    <Figures key="key">{note.note_key}</Figures>,
    inColumns ? (
      task && <React.Fragment key="by">written{task}</React.Fragment>
    ) : (
      <React.Fragment key="by">
        by {writerWords(note)}
        {task}, {formatDay(note.created_at)}
      </React.Fragment>
    ),
    // A person's own is kept from the start: only an agent's was kept later.
    note.kept_at && by.role_id ? <React.Fragment key="kept">kept {formatDay(note.kept_at)}</React.Fragment> : null,
    wrong ? (
      <React.Fragment key="wrong">
        reported wrong{wrong.role_id ? ` by ${humanize(wrong.role_id)}` : ""}: “{wrong.reason}”
      </React.Fragment>
    ) : null,
    note.discarded?.reason ? <React.Fragment key="discarded">discarded: “{note.discarded.reason}”</React.Fragment> : null,
    note.finding ? (
      <React.Fragment key="finding">
        until the finding{" "}
        <Link
          className="row-link"
          href={paths.projectFindings(note.project_id, { finding: note.finding.finding_key })}
          title={note.finding.title}
        >
          <Figures>{note.finding.finding_key}</Figures>
        </Link>{" "}
        is closed
      </React.Fragment>
    ) : null,
    note.ends_at ? <React.Fragment key="until">until {lastDay(note.ends_at)}</React.Fragment> : null,
    reach ? <React.Fragment key="reach">{reach}</React.Fragment> : null,
    <React.Fragment key="given">{givenWords(note)}</React.Fragment>,
  ].filter(Boolean);
  return (
    <p className="note__meta">
      {facts.map((fact) => (
        <React.Fragment key={fact.key}>
          <span className="note__fact">{fact}</span>{" "}
        </React.Fragment>
      ))}
    </p>
  );
}

/** What a person may do with a note; `decide` is what `useNoteDecisions` answers for it. */
export function NoteActions({ note, decide }) {
  const { kept } = noteState(note);
  const wrong = note.state === NOTE_STATES.reportedWrong;
  return (
    <>
      {kept ? null : (
        <Button small aria-disabled={decide.busy} aria-label={`${wrong ? "Keep anyway" : "Keep"}, ${note.note_key}`} onClick={decide.onKeep}>
          {wrong ? "Keep anyway" : "Keep"}
        </Button>
      )}
      {/* One that is tied to a finding has its fix already; one reported wrong is decided first. */}
      {kept || wrong || note.finding ? null : (
        <Button small variant="ghost" aria-label={`Make a fix, ${note.note_key}`} onClick={decide.onFix}>
          Make a fix
        </Button>
      )}
      <Button small variant="ghost" aria-label={`Discard, ${note.note_key}`} onClick={decide.onDiscard}>
        Discard
      </Button>
    </>
  );
}

/**
 * One note: its text, whether it is kept and what is known of it, with what a
 * person may do with it at its end: always in sight while it waits for them,
 * else as any row's buttons. `reach` is whom it is given to; `decide` what
 * `useNoteDecisions` answers for it, or null where nothing may be done;
 * `current` that it is the one the address names.
 */
export function NoteRow({ note, reach = "", decide = null, current = false }) {
  const waits = Boolean(decide) && !noteState(note).kept;
  return (
    <li className={waits ? "note note--waits" : "note"} data-place={note.id} tabIndex={-1} aria-current={current ? "true" : undefined}>
      <div className="note__words">
        <p className="note__text">“{note.text}”</p>
        <NoteFacts note={note} reach={reach} waits={waits} />
      </div>
      {decide ? (
        <div className="note__actions">
          <NoteActions note={note} decide={decide} />
        </div>
      ) : null}
    </li>
  );
}
