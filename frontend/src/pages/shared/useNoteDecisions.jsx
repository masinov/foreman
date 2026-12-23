import React, { useState } from "react";

import { useApiClient, useDataRefresh } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { discardNote, keepNote } from "../../api/notes";
import { useNotice } from "../../ui/Toast";
import { FixNoteDialog } from "./NoteDialogs";
import { ReasonDialog } from "./ReasonDialog";

/**
 * What a person does with a note: keep it, make a fix of it, discard it. The
 * same wherever notes are listed.
 *
 * Returns `decide(note)` (what a `NoteRow` needs), `dialogs` to put on the
 * page, the `notice` of a refusal, and `done(sentence)` for what else changes
 * a note. A change is no event of the project, so everything on screen is read
 * again after one: the list, and the counts in the tabs and the bar.
 */
export function useNoteDecisions() {
  const client = useApiClient();
  const { refresh } = useDataRefresh();
  const [notice, setNotice] = useNotice();
  const [fixing, setFixing] = useState(null);
  const [discarding, setDiscarding] = useState(null);
  const [keeping, setKeeping] = useState(null);

  function done(text) {
    setNotice({ error: false, text });
    refresh();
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

  const decide = (note) => ({
    busy: keeping === note.id,
    onKeep: () => keep(note),
    onFix: () => setFixing(note),
    onDiscard: () => setDiscarding(note),
  });

  const dialogs = (
    <>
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
    </>
  );

  return { decide, dialogs, notice, done };
}
