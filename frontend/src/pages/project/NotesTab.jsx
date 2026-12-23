import React, { useEffect, useRef, useState } from "react";

import { getSession } from "../../api/access";
import { ABOUT, listNotes, NOTE_STATES } from "../../api/notes";
import { getProjectSettings } from "../../api/projects";
import { listProjectResources, PLACES } from "../../api/resources";
import { useResource } from "../../api/useResource";
import { listWorkers } from "../../api/workers";
import { paths } from "../../app/paths";
import { Link, useRoute } from "../../app/router";
import { Button } from "../../ui/Button";
import { Disclosure } from "../../ui/Disclosure";
import { Mono } from "../../ui/Mono";
import { SectionHeading } from "../../ui/SectionHeading";
import { Surface } from "../../ui/Surface";
import { plural } from "../../ui/format";
import { useFocusKept } from "../../ui/useFocusKept";
import { BACKEND_NAMES } from "../settings/definitionWords";
import { WriteNoteDialog } from "../shared/NoteDialogs";
import { NoteRow } from "../shared/NoteRow";
import { backendName, isStanding, stepsWords } from "../shared/noteWords";
import { resourceTitle } from "../shared/resourceWords";
import { useNoteDecisions } from "../shared/useNoteDecisions";

import "../../styles/resources.css";

const FILTERS = [
  { key: "all", label: "All" },
  { key: ABOUT.project, label: "Project", none: "No note is about the project itself." },
  { key: ABOUT.worker, label: "Machines", none: "No note is about a machine." },
  { key: ABOUT.resource, label: "Resources", none: "No note is about a resource." },
  { key: ABOUT.backend, label: "Backends", none: "No note is about a backend." },
];

/** What a note is about, a link to its page where the reader has one. */
function Subject({ note, seesMachines }) {
  const { kind, id, name, worker_name: workerName } = note.about ?? {};
  if (kind === ABOUT.backend) return <>the backend {backendName(id)}</>;
  if (kind === ABOUT.worker) {
    if (!name) return <>a machine no longer there</>;
    return (
      <>
        the machine{" "}
        {seesMachines ? (
          <Link className="row-link" href={paths.worker(name)}>
            <Mono>{name}</Mono>
          </Link>
        ) : (
          <Mono>{name}</Mono>
        )}
      </>
    );
  }
  if (kind === ABOUT.resource) {
    if (!name) return <>a resource no longer there</>;
    return (
      <>
        the resource{" "}
        <Link className="row-link" href={paths.projectResource(note.project_id, { name, worker_name: workerName })}>
          <Mono>{name}</Mono>
        </Link>
        {workerName ? (
          <>
            {" "}
            of <Mono>{workerName}</Mono>
          </>
        ) : null}
      </>
    );
  }
  return <>the project</>;
}

/** The project's settings on notes, as what they do. They are set at the terminal. */
function Rules({ projectId, settings }) {
  if (!settings.notes) {
    return (
      <p className="empty">
        Notes are off for this project: agents write none and no step is given one. They are turned on with{" "}
        <Mono>foreman config {projectId} --set notes=true</Mono>.
      </p>
    );
  }
  const onlyKept = settings.note_acceptance === "kept";
  return (
    <dl className="summary">
      <div className="summary__item">
        <dt>Notes</dt>
        <dd>on for this project</dd>
      </div>
      <div className="summary__item">
        <dt>A step is given</dt>
        <dd className="secondary">
          {onlyKept ? "kept notes only" : "kept notes first, then the newest reported"}, up to {settings.max_notes_per_step}
        </dd>
      </div>
      <div className="summary__item">
        <dt>Reported notes</dt>
        <dd className="secondary">
          {onlyKept ? "given to no step until a person keeps them" : "given to steps, as an agent’s advice"} (
          <Mono>note_acceptance</Mono>)
        </dd>
      </div>
    </dl>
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

/**
 * The project's notes, a tab of the Backlog beside Findings
 * (docs/design/navigation-draft/12; ADR-0053 decision 7): those that wait for
 * a person, then the kept ones, then what was discarded or has ended.
 */
export function NotesTab({ projectId, projects, tabLine }) {
  const root = useFocusKept();
  const list = useResource(["project-notes", projectId], (client, options) => listNotes(client, projectId, options));
  const settings = useResource(["project-settings", projectId], (client, options) => getProjectSettings(client, projectId, options)).data?.effective;
  const administrator = Boolean(useResource(["session"], getSession).data?.is_administrator);
  const { decide, dialogs, notice, done } = useNoteDecisions();
  const [filter, setFilter] = useState("all");
  const [writing, setWriting] = useState(false);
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

  const projectNames = Object.fromEntries(projects.map((project) => [project.id, project.name]));
  const canDecide = list.data?.canDecide ?? false;
  const shown = (list.data?.notes ?? []).filter((note) => filter === "all" || note.about?.kind === filter);
  const kept = shown.filter((note) => note.state === NOTE_STATES.kept);
  const waiting = shown.filter((note) => isStanding(note) && note.state !== NOTE_STATES.kept);
  const earlier = shown.filter((note) => !isStanding(note));

  const rows = (notes) => (
    <ul className="notes__list">
      {notes.map((note) => (
        <NoteRow
          key={note.id}
          note={note}
          current={note.id === namedId}
          subject={<Subject note={note} seesMachines={administrator} />}
          reach={settings?.notes ? stepsWords(note, projectNames, { onlyKept: settings.note_acceptance === "kept" }) : ""}
          decide={canDecide && isStanding(note) ? decide(note) : null}
        />
      ))}
    </ul>
  );

  return (
    <>
      {tabLine(
        <>
          <span className="tabs__label" aria-hidden="true">
            About
          </span>
          <div className="filter-group" role="group" aria-label="About">
            {FILTERS.map((entry) => (
              <Button
                key={entry.key}
                variant="quiet"
                inRow
                className="filter-group__option"
                aria-pressed={entry.key === filter}
                onClick={() => setFilter(entry.key)}
              >
                {entry.label}
              </Button>
            ))}
          </div>
          {canDecide ? (
            <Button icon="plus" onClick={() => setWriting(true)}>
              Write a note
            </Button>
          ) : null}
        </>,
      )}
      <div className="notes-tab" role="group" aria-label="Notes" ref={root} tabIndex={-1}>
        {settings ? <Rules projectId={projectId} settings={settings} /> : null}
        {notice || list.error ? (
          <p className="notice notice--error" role="alert">
            {notice?.text ?? list.error}
          </p>
        ) : null}
        {waiting.length ? (
          <section className="page-section" aria-labelledby="notes-waiting">
            <SectionHeading
              id="notes-waiting"
              title={canDecide ? "Reported, waiting for you" : "Reported, waiting for a person"}
              count={waiting.length}
              attention={canDecide}
              plain
            />
            <Surface className="notes-tab__waiting">{rows(waiting)}</Surface>
          </section>
        ) : null}
        {kept.length ? (
          <section className="page-section" aria-labelledby="notes-kept">
            <SectionHeading id="notes-kept" title="Kept" count={kept.length} />
            {rows(kept)}
          </section>
        ) : null}
        {list.data && !waiting.length && !kept.length ? (
          <p className="empty">
            {FILTERS.find((entry) => entry.key === filter).none ??
              `No notes yet. An agent leaves one when whoever works next should know something${canDecide ? ", or you write one" : ""}.`}
          </p>
        ) : null}
        {earlier.length ? (
          // A new key opens it for a note that was just looked up and is in it.
          <Disclosure
            key={earlier.some((note) => note.id === namedId) ? namedId : "earlier"}
            defaultOpen={earlier.some((note) => note.id === namedId)}
            summary={`${plural(earlier.length, "earlier note")}, discarded or ended, kept on record`}
          >
            {rows(earlier)}
          </Disclosure>
        ) : null}
      </div>
      <WriteNoteDialog
        open={writing}
        title="Write a note"
        subjects={subjects}
        projects={[{ id: projectId }]}
        mayKeepForAll={administrator}
        onClose={() => setWriting(false)}
        onWritten={(result) => {
          setWriting(false);
          done(`${result?.note?.note_key ?? "The note"} is written.`);
        }}
      />
      {dialogs}
    </>
  );
}
