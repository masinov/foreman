import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { discardNote, keepNote, listNotesAbout, NOTE_STATES } from "../../api/notes";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { formatDay, plural } from "../../ui/format";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { useNotice } from "../../ui/Toast";
import { useFocusKept } from "../../ui/useFocusKept";
import { FixNoteDialog, WriteNoteDialog } from "./NoteDialogs";
import { givenWords, lastDay, noteState, reachWords, writerWords } from "./noteWords";
import { ReasonDialog } from "./ReasonDialog";

/** What is known of a note, quiet, after its text: who, where, how long and for whom. */
function Meta({ note, projectNames }) {
  const by = note.written_by ?? {};
  const facts = [
    <Mono key="key">{note.note_key}</Mono>,
    <React.Fragment key="by">
      by {writerWords(note)}
      {by.task_key ? (
        <>
          {" in "}
          {by.task_id ? (
            <Link className="row-link" href={paths.task(by.task_id)}>
              <Mono>{by.task_key}</Mono>
            </Link>
          ) : (
            <Mono>{by.task_key}</Mono>
          )}
        </>
      ) : null}
      , {formatDay(note.created_at)}
    </React.Fragment>,
    note.reported_wrong ? <React.Fragment key="wrong">reported wrong: “{note.reported_wrong.reason}”</React.Fragment> : null,
    note.finding ? (
      <React.Fragment key="finding">
        until the finding{" "}
        <Link
          className="row-link"
          href={paths.projectFindings(note.project_id, { q: note.finding.finding_key })}
          title={note.finding.title}
        >
          <Mono>{note.finding.finding_key}</Mono>
        </Link>{" "}
        is closed
      </React.Fragment>
    ) : null,
    note.ends_at ? <React.Fragment key="until">until {lastDay(note.ends_at)}</React.Fragment> : null,
    <React.Fragment key="reach">{reachWords(note, projectNames)}</React.Fragment>,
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

function Note({ note, projectNames, busy, onKeep, onFix, onDiscard }) {
  const { kept, text } = noteState(note);
  const wrong = note.state === NOTE_STATES.reportedWrong;
  return (
    <li className="note" data-place={note.id} tabIndex={-1}>
      <div className="note__words">
        <p className={kept ? "note__state" : "note__state note__state--reported"}>
          <span className={kept ? "note__mark" : "note__mark note__mark--open"} aria-hidden="true" />
          {text}
        </p>
        <p className={kept ? "note__text" : "note__text note__text--reported"}>“{note.text}”</p>
        <Meta note={note} projectNames={projectNames} />
      </div>
      <div className="note__actions">
        {kept ? null : (
          <Button inRow variant="gold-outline" aria-disabled={busy} aria-label={`${wrong ? "Keep anyway" : "Keep"}, ${note.note_key}`} onClick={onKeep}>
            {wrong ? "Keep anyway" : "Keep"}
          </Button>
        )}
        {/* One that is tied to a finding has its fix already; one reported wrong is decided first. */}
        {kept || wrong || note.finding ? null : (
          <Button inRow aria-label={`Make a fix, ${note.note_key}`} onClick={onFix}>
            Make a fix
          </Button>
        )}
        <Button inRow aria-label={`Discard, ${note.note_key}`} onClick={onDiscard}>
          Discard
        </Button>
      </div>
    </li>
  );
}

/**
 * The notes about one worker or resource, with what a person may do with each
 * (docs/design/navigation-draft/13 and 14; ADR-0053 decision 7), kept
 * first, as the steps are given them. `projects` (`{ id, name }`) are those whose
 * notes are read; `writeAbout` names the subject for a new note
 * (`resource:staging`), and without it none is written here.
 */
export function Notes({ about, title, note: given, empty, projects, projectNames, writeAbout = null, mayKeepForAll = false }) {
  const client = useApiClient();
  const root = useFocusKept();
  const ids = projects.map((project) => project.id);
  const notes = useResource(["notes-about", about.kind, about.id, ids], (api, options) => listNotesAbout(api, ids, about, options), {
    enabled: ids.length > 0,
  });
  const [notice, setNotice] = useNotice();
  const [writing, setWriting] = useState(false);
  const [fixing, setFixing] = useState(null);
  const [discarding, setDiscarding] = useState(null);
  const [keeping, setKeeping] = useState(null);

  const all = ids.length ? notes.data : [];
  const standing = (all ?? []).filter((note) => note.state !== NOTE_STATES.discarded && note.state !== NOTE_STATES.ended);
  const earlier = (all ?? []).length - standing.length;

  function done(text) {
    setNotice({ error: false, text });
    notes.reload();
  }

  async function keep(note) {
    if (keeping) return;
    setKeeping(note.id);
    setNotice(null);
    try {
      await keepNote(client, note.project_id, note.id);
      done(`${note.note_key} is kept.`);
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setKeeping(null);
    }
  }

  return (
    <section className="page-section notes" aria-labelledby="notes-title" ref={root} tabIndex={-1}>
      <SectionHeading
        id="notes-title"
        title={title}
        note={given}
        actions={writeAbout && projects.length ? <Button onClick={() => setWriting(true)}>Write a note</Button> : null}
      />
      {notice || notes.error ? (
        <p className="notice notice--error" role="alert">
          {notice?.text ?? notes.error}
        </p>
      ) : null}
      {all && !standing.length ? <p className="empty">{empty}</p> : null}
      {standing.length ? (
        <ul className="notes__list">
          {standing.map((note) => (
            <Note
              key={note.id}
              note={note}
              projectNames={projectNames}
              busy={keeping === note.id}
              onKeep={() => keep(note)}
              onFix={() => setFixing(note)}
              onDiscard={() => setDiscarding(note)}
            />
          ))}
        </ul>
      ) : null}
      {earlier ? (
        <p className="quiet">
          {plural(earlier, "earlier note")}, discarded or ended, {earlier === 1 ? "is" : "are"} kept on record.
        </p>
      ) : null}
      <WriteNoteDialog
        open={writing}
        title={title.replace(/^Notes/, "Write a note")}
        about={writeAbout}
        projects={projects}
        mayKeepForAll={mayKeepForAll}
        onClose={() => setWriting(false)}
        onWritten={(result) => {
          setWriting(false);
          done(`${result?.note?.note_key ?? "The note"} is written.`);
        }}
      />
      <FixNoteDialog
        note={fixing}
        onClose={() => setFixing(null)}
        onFixed={(result) => {
          setFixing(null);
          done(`${result?.finding?.finding_key ?? "A finding"} is filed from ${result?.note?.note_key ?? "the note"}.`);
        }}
      />
      <ReasonDialog
        open={Boolean(discarding)}
        title={discarding ? `Discard ${discarding.note_key}?` : ""}
        effect="No step is given it any more. It stays on record, with your reason."
        ask="Why discard it"
        required
        confirm="Discard"
        doing="Discarding…"
        run={(reason) => discardNote(client, discarding.project_id, discarding.id, reason)}
        onClose={() => setDiscarding(null)}
        onDone={() => {
          const key = discarding.note_key;
          setDiscarding(null);
          done(`${key} is discarded.`);
        }}
      />
    </section>
  );
}
