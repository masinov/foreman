import React, { useEffect, useRef, useState } from "react";

import { getSession } from "../../api/access";
import { ABOUT, listNotes, NOTE_STATES } from "../../api/notes";
import { getProjectSettings } from "../../api/projects";
import { listProjectResources, PLACES } from "../../api/resources";
import { useResource } from "../../api/useResource";
import { listWorkers } from "../../api/workers";
import { getWorkspace } from "../../api/workspace";
import { paths } from "../../app/paths";
import { Link, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { ControlLine } from "../../ui/ControlLine";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { BESIDE, Table } from "../../ui/Table";
import { formatNear } from "../../ui/format";
import { useFocusKept } from "../../ui/useFocusKept";
import { DetailsGroup, DetailsList, WithDetails } from "../../ui/WithDetails";
import { WriteNoteDialog } from "../shared/NoteDialogs";
import { NoteActions, NoteFacts, NoteRow } from "../shared/NoteRow";
import { backendName, isStanding, reachWords, writerWords } from "../shared/noteWords";
import { resourceTitle } from "../shared/resourceWords";
import { useNoteDecisions } from "../shared/useNoteDecisions";
import { BACKEND_NAMES } from "./definitionWords";

import "../../styles/resources.css";

const FILTERS = [
  { key: "all", label: "All", none: "No notes yet." },
  { key: ABOUT.project, label: "Project", none: "No note is about the project itself." },
  { key: ABOUT.worker, label: "Machines", none: "No note is about a machine." },
  { key: ABOUT.resource, label: "Resources", none: "No note is about a resource." },
  { key: ABOUT.backend, label: "Backends", none: "No note is about a backend." },
];

/** A machine by its name, a link to its page for whoever has it (an administrator). */
function MachineName({ name, linked }) {
  if (!name) return "A machine no longer there";
  return linked ? (
    <Link className="row-link" href={paths.worker(name)}>
      {name}
    </Link>
  ) : (
    name
  );
}

/** What a note is about, a link to its page where the reader has one. */
function Subject({ note, seesMachines }) {
  const { kind, id, name, worker_name: workerName } = note.about ?? {};
  if (kind === ABOUT.backend) return backendName(id);
  if (kind === ABOUT.worker) return <MachineName name={name} linked={seesMachines} />;
  if (kind === ABOUT.resource) {
    if (!name) return "A resource no longer there";
    return (
      <>
        <Link className="row-link" href={paths.projectResource(note.project_id, { name, worker_name: workerName })}>
          {name}
        </Link>
        {workerName ? ` of ${workerName}` : ""}
      </>
    );
  }
  return "Project";
}

/** What the project does with notes. It is set at the terminal. */
function Rules({ projectId, settings }) {
  const onlyKept = settings.note_acceptance === "kept";
  return (
    <DetailsGroup title="Given to steps">
      <DetailsList
        rows={[
          {
            key: "notes",
            term: "Notes",
            value: settings.notes ? (
              "On"
            ) : (
              <>
                Off. <Mono>foreman config {projectId} --set notes=true</Mono>
              </>
            ),
          },
          settings.notes ? { key: "most", term: "Most per step", value: <Figures>{settings.max_notes_per_step}</Figures> } : null,
          settings.notes
            ? {
                key: "reported",
                term: "Reported notes",
                value: (
                  <>
                    {onlyKept ? "Not until kept" : "After the kept ones"} <Mono quiet>note_acceptance</Mono>
                  </>
                ),
              }
            : null,
        ]}
      />
    </DetailsGroup>
  );
}

/**
 * What a person may write a note about, as the API takes it: the project, a
 * backend, a resource the project names, and for an administrator, who alone
 * sees them, a machine.
 */
function useSubjects(projectId, { enabled, seesMachines }) {
  const resources = useResource(["project-resources", projectId], (client, options) => listProjectResources(client, projectId, options), {
    enabled,
  }).data;
  const workers = useResource(["workers"], listWorkers, { enabled: enabled && seesMachines }).data;
  const subjects = [{ value: ABOUT.project, label: "The project" }];
  for (const worker of workers ?? []) {
    if (!worker.revoked_at) subjects.push({ value: `worker:${worker.name}`, label: `Machine ${worker.name}`, shareable: true });
  }
  for (const resource of resources ?? []) {
    const value = `resource:${resource.name}`;
    // The project's own comes first, and is the one the name means.
    if (resource.place === PLACES.worker || resource.caps_backend || subjects.some((subject) => subject.value === value)) continue;
    subjects.push({ value, label: `Resource ${resourceTitle(resource)}`, shareable: resource.place === PLACES.server });
  }
  for (const [id, name] of Object.entries(BACKEND_NAMES)) subjects.push({ value: `backend:${id}`, label: `Backend ${name}`, shareable: true });
  return subjects;
}

/** The kept notes about machines, each machine with its own. */
function MachinesNotes({ notes, seesMachines, row }) {
  if (!notes.length) return null;
  const machines = new Map();
  for (const note of notes) {
    const { id, name } = note.about;
    if (!machines.has(id)) machines.set(id, { id, name, notes: [] });
    machines.get(id).notes.push(note);
  }
  return (
    <DetailsGroup title="Machines’ notes" count={notes.length}>
      {[...machines.values()].map((machine) => (
        <section key={machine.id} className="machine-notes" aria-labelledby={`notes-of-${machine.id}`}>
          <h3 className="machine-notes__name" id={`notes-of-${machine.id}`}>
            <MachineName name={machine.name} linked={seesMachines} />
          </h3>
          <ul className="notes__list">{machine.notes.map(row)}</ul>
        </section>
      ))}
    </DetailsGroup>
  );
}

/** What was discarded or has ended: its band alone, until a person opens it. */
function EarlierNotes({ count, open, children }) {
  const [shown, setShown] = useState(open);
  return (
    <Section title="Earlier notes" count={count} note="discarded or ended" expanded={shown} onToggle={setShown}>
      {shown ? children : null}
    </Section>
  );
}

/**
 * The project's notes, a tab of its Settings (docs/design/look/21-notes.html;
 * ADR-0053 decision 7): those that wait for a person, then the kept ones, then
 * what was discarded or has ended. The kept notes about machines are beside
 * them, and on each machine's page. `writing` opens the dialog that writes one,
 * whose button is on the tab line where `onMayWrite` said the person may.
 */
export function NotesTab({ projectId, writing, onWritingEnd, onMayWrite }) {
  const root = useFocusKept();
  const projects = useResource(["workspace"], getWorkspace).data?.projects ?? [];
  const list = useResource(["project-notes", projectId], (client, options) => listNotes(client, projectId, options));
  const settings = useResource(["project-settings", projectId], (client, options) => getProjectSettings(client, projectId, options)).data?.effective;
  const administrator = Boolean(useResource(["session"], getSession).data?.is_administrator);
  const { decide, dialogs, notice, done } = useNoteDecisions();
  const [filter, setFilter] = useState("all");
  // One note by its key, opened from the find field: its row, wherever it is in the list.
  const named = (useRoute().query.get("note") ?? "").toUpperCase();
  const namedId = (named && list.data?.notes.find((note) => note.note_key.toUpperCase() === named)?.id) || null;
  const shownOnce = useRef(null);
  useEffect(() => {
    if (!namedId || shownOnce.current === namedId) return;
    // The filter may leave it out: this runs again with the whole list on screen.
    setFilter("all");
    if (filter !== "all") return;
    shownOnce.current = namedId;
    const row = [...root.current.querySelectorAll("[data-place]")].find((entry) => entry.dataset.place === namedId);
    row?.scrollIntoView?.({ block: "center" });
    row?.focus({ preventScroll: true });
  }, [namedId, filter, root]);
  const subjects = useSubjects(projectId, { enabled: writing, seesMachines: administrator });

  const canDecide = list.data?.canDecide ?? false;
  useEffect(() => {
    onMayWrite(canDecide);
  }, [canDecide, onMayWrite]);

  const projectNames = Object.fromEntries(projects.map((project) => [project.id, project.name]));
  const shown = (list.data?.notes ?? []).filter((note) => filter === "all" || note.about?.kind === filter);
  const keptOnes = shown.filter((note) => note.state === NOTE_STATES.kept);
  const kept = keptOnes.filter((note) => note.about?.kind !== ABOUT.worker);
  const ofMachines = keptOnes.filter((note) => note.about?.kind === ABOUT.worker);
  const waiting = shown.filter((note) => isStanding(note) && note.state !== NOTE_STATES.kept);
  const earlier = shown.filter((note) => !isStanding(note));

  // Whom else it is given to: that it is this project's own goes without saying.
  const reach = (note) => (note.kept_for_all || note.kept_for?.length ? reachWords(note, projectNames) : "");
  const may = (note) => (canDecide && isStanding(note) ? decide(note) : null);

  // Who and when are at the row's end (drawing 21).
  const columns = [
    {
      key: "about",
      header: "About",
      track: "var(--column-min-width)",
      render: (note) => (
        <span className="quiet">
          <Subject note={note} seesMachines={administrator} />
        </span>
      ),
    },
    {
      key: "note",
      phone: "main",
      header: "Note",
      fill: true,
      render: (note) => (
        <div className="notes__words" data-place={note.id} tabIndex={-1} aria-current={note.id === namedId ? "true" : undefined}>
          <p className="note__text">{note.text}</p>
          <NoteFacts note={note} reach={reach(note)} waits={canDecide && note.state !== NOTE_STATES.kept && isStanding(note)} inColumns />
        </div>
      ),
    },
    { key: "by", header: "By", track: BESIDE, render: (note) => <span className="quiet">{writerWords(note)}</span> },
    { key: "date", phone: "beside", header: "Date", numeric: true, render: (note) => <Figures quiet>{formatNear(note.created_at)}</Figures> },
  ];
  // What waits has its buttons in sight at the row's end; a kept one shows its own before who and when, which stay there.
  const actions = (inSight) => ({
    key: "actions",
    phone: "end",
    track: BESIDE,
    header: <span className="visually-hidden">Actions</span>,
    [inSight ? "atEnd" : "actions"]: true,
    render: (note) =>
      may(note) ? (
        <span className="row-buttons">
          <NoteActions note={note} decide={may(note)} />
        </span>
      ) : null,
  });
  const table = (caption, notes, shown = columns) => (
    <Table caption={caption} className="notes__table" hideHeader columns={shown} rows={notes} selected={(note) => note.id === namedId} />
  );

  return (
    <>
      <ControlLine>
        <span className="control-line__label" aria-hidden="true">
          About
        </span>
        <div className="filter-group" role="group" aria-label="About">
          {FILTERS.map((entry) => (
            <Button
              key={entry.key}
              variant="ghost"
              className="filter-group__option"
              aria-pressed={entry.key === filter}
              onClick={() => setFilter(entry.key)}
            >
              {entry.label}
            </Button>
          ))}
        </div>
      </ControlLine>
      <Page className="notes-tab" role="group" aria-label="Notes" ref={root} tabIndex={-1}>
        {notice || list.error ? (
          <p className="notice notice--error" role="alert">
            {notice?.text ?? list.error}
          </p>
        ) : null}
        <WithDetails
          label="What steps are given, and machines’ notes"
          details={
            <>
              {settings ? <Rules projectId={projectId} settings={settings} /> : null}
              <MachinesNotes
                notes={ofMachines}
                seesMachines={administrator}
                row={(note) => <NoteRow key={note.id} note={note} reach={reach(note)} decide={may(note)} current={note.id === namedId} />}
              />
            </>
          }
        >
          {waiting.length ? (
            <Section id="notes-waiting" title="To decide" count={waiting.length} attention={canDecide}>
              {table("Notes to decide", waiting, canDecide ? [...columns, actions(true)] : columns)}
            </Section>
          ) : null}
          {kept.length ? (
            <Section id="notes-kept" title="Kept" count={kept.length}>
              {table("Kept notes", kept, canDecide ? [...columns.slice(0, 2), actions(false), ...columns.slice(2)] : columns)}
            </Section>
          ) : null}
          {list.data && !waiting.length && !keptOnes.length ? (
            <p className="empty">{FILTERS.find((entry) => entry.key === filter).none}</p>
          ) : null}
          {earlier.length ? (
            // A new key opens it for a note that was just looked up and is in it.
            <EarlierNotes key={earlier.some((note) => note.id === namedId) ? namedId : "earlier"} count={earlier.length} open={earlier.some((note) => note.id === namedId)}>
              {table("Earlier notes", earlier)}
            </EarlierNotes>
          ) : null}
        </WithDetails>
      </Page>
      <WriteNoteDialog
        open={writing}
        title="Write a note"
        subjects={subjects}
        projects={[{ id: projectId }]}
        mayKeepForAll={administrator}
        onClose={onWritingEnd}
        onWritten={(result) => {
          onWritingEnd();
          done(`${result?.note?.note_key ?? "The note"} is written.`);
        }}
      />
      {dialogs}
    </>
  );
}
