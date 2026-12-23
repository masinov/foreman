import React, { useState } from "react";

import { listNotesAbout } from "../../api/notes";
import { useResource } from "../../api/useResource";
import { Button } from "../../ui/Button";
import { plural } from "../../ui/format";
import { SectionHeading } from "../../ui/SectionHeading";
import { useFocusKept } from "../../ui/useFocusKept";
import { WriteNoteDialog } from "./NoteDialogs";
import { NoteRow } from "./NoteRow";
import { isStanding, reachWords } from "./noteWords";
import { useNoteDecisions } from "./useNoteDecisions";

/**
 * The notes about one worker or resource, with what a person may do with each
 * (docs/design/navigation-draft/13 and 14; ADR-0053 decision 7), kept
 * first, as the steps are given them. `projects` (`{ id, name }`) are those whose
 * notes are read; `writeAbout` names the subject for a new note
 * (`resource:staging`), and without it none is written here.
 */
export function Notes({ about, title, note: given, empty, projects, projectNames, writeAbout = null, mayKeepForAll = false }) {
  const root = useFocusKept();
  const ids = projects.map((project) => project.id);
  const notes = useResource(["notes-about", about.kind, about.id, ids], (api, options) => listNotesAbout(api, ids, about, options), {
    enabled: ids.length > 0,
  });
  const { decide, dialogs, notice, done } = useNoteDecisions();
  const [writing, setWriting] = useState(false);

  const all = ids.length ? notes.data : [];
  const standing = (all ?? []).filter(isStanding);
  const earlier = (all ?? []).length - standing.length;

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
            <NoteRow key={note.id} note={note} reach={reachWords(note, projectNames)} decide={decide(note)} />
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
        subjects={[{ value: writeAbout, shareable: true }]}
        projects={projects}
        mayKeepForAll={mayKeepForAll}
        onClose={() => setWriting(false)}
        onWritten={(result) => {
          setWriting(false);
          done(`${result?.note?.note_key ?? "The note"} is written.`);
        }}
      />
      {dialogs}
    </section>
  );
}
