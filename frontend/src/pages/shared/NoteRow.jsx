import React from "react";

import { NOTE_STATES } from "../../api/notes";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { formatDay, humanize } from "../../ui/format";
import { Figures } from "../../ui/Figures";
import { givenWords, lastDay, noteState, writerWords } from "./noteWords";

/** What is known of a note, quiet, after its text: what it is about, who, where, how long and for whom. */
function Meta({ note, subject, reach }) {
  const by = note.written_by ?? {};
  const wrong = note.reported_wrong;
  const facts = [
    <Figures key="key">{note.note_key}</Figures>,
    subject ? <React.Fragment key="about">about {subject}</React.Fragment> : null,
    <React.Fragment key="by">
      by {writerWords(note)}
      {by.task_key ? (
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
      ) : null}
      , {formatDay(note.created_at)}
    </React.Fragment>,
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
          href={paths.projectFindings(note.project_id, { q: note.finding.finding_key })}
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
      {facts.map((fact, index) => (
        <React.Fragment key={fact.key}>
          {index ? " · " : null}
          {fact}
        </React.Fragment>
      ))}
    </p>
  );
}

/**
 * One note: whether it is kept, its text and what is known of it, with what a
 * person may do with it at its end. `subject` is what it is about, where the
 * page does not say it already; `reach` whom it is given to; `decide` what
 * `useNoteDecisions` answers for it, or null where nothing may be done;
 * `current` that it is the one the address names.
 */
export function NoteRow({ note, subject = null, reach = "", decide = null, current = false }) {
  const { kept, text } = noteState(note);
  const wrong = note.state === NOTE_STATES.reportedWrong;
  return (
    <li className="note" data-place={note.id} tabIndex={-1} aria-current={current ? "true" : undefined}>
      <div className="note__words">
        <p className={kept ? "note__state" : "note__state note__state--reported"}>
          <span className={kept ? "note__mark" : "note__mark note__mark--open"} aria-hidden="true" />
          {text}
        </p>
        <p className={kept ? "note__text" : "note__text note__text--reported"}>“{note.text}”</p>
        <Meta note={note} subject={subject} reach={reach} />
      </div>
      {decide ? (
        <div className="note__actions">
          {kept ? null : (
            <Button small variant="ordinary" aria-disabled={decide.busy} aria-label={`${wrong ? "Keep anyway" : "Keep"}, ${note.note_key}`} onClick={decide.onKeep}>
              {wrong ? "Keep anyway" : "Keep"}
            </Button>
          )}
          {/* One that is tied to a finding has its fix already; one reported wrong is decided first. */}
          {kept || wrong || note.finding ? null : (
            <Button small aria-label={`Make a fix, ${note.note_key}`} onClick={decide.onFix}>
              Make a fix
            </Button>
          )}
          <Button small aria-label={`Discard, ${note.note_key}`} onClick={decide.onDiscard}>
            Discard
          </Button>
        </div>
      ) : null}
    </li>
  );
}
