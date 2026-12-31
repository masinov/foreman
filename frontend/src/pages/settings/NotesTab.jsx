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
import { ControlLine, FilterGroup } from "../../ui/ControlLine";
import { Figures } from "../../ui/Figures";
import { Group } from "../../ui/Group";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { BESIDE, Table } from "../../ui/Table";
import { TabControls } from "../../ui/Tabs";
import { formatNear } from "../../ui/format";
import { useFocusKept } from "../../ui/useFocusKept";
import { DetailsGroup, DetailsList, WithDetails } from "../../ui/WithDetails";
import { WriteNoteDialog } from "../shared/NoteDialogs";
import { NoteActions, NoteFacts } from "../shared/NoteRow";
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

/**
 * The project's notes, a tab of its Settings (docs/design/look/21-notes.html;
 * ADR-0053 decision 7), one list: those that wait for a person, then the kept ones, then
 * what was discarded or has ended, whatever each is about. A machine's are on its
 * page too. The button that writes one is on the tab line.
 */
export function NotesTab({ projectId }) {
  const root = useFocusKept();
  const projects = useResource(["workspace"], getWorkspace).data?.projects ?? [];
  const list = useResource(["project-notes", projectId], (client, options) => listNotes(client, projectId, options));
  const settings = useResource(["project-settings", projectId], (client, options) => getProjectSettings(client, projectId, options)).data?.effective;
  const administrator = Boolean(useResource(["session"], getSession).data?.is_administrator);
  const { decide, dialogs, notice, done } = useNoteDecisions();
  const [filter, setFilter] = useState("all");
  const [writing, setWriting] = useState(false);
  // What a person did with the group of the ended ones: until then it is folded, unless the named note is in it.
  const [earlierShown, setEarlierShown] = useState(null);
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
  const projectNames = Object.fromEntries(projects.map((project) => [project.id, project.name]));
  const shown = (list.data?.notes ?? []).filter((note) => filter === "all" || note.about?.kind === filter);
  const kept = shown.filter((note) => note.state === NOTE_STATES.kept);
  const waiting = shown.filter((note) => isStanding(note) && note.state !== NOTE_STATES.kept);
  const earlier = shown.filter((note) => !isStanding(note));
  const earlierOpen = earlierShown ?? earlier.some((note) => note.id === namedId);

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
    { key: "date", header: "Date", numeric: true, render: (note) => <Figures quiet>{formatNear(note.created_at)}</Figures> },
  ];
  // What waits has its buttons in sight at the row's end; a kept one shows its own before who and when, which stay there.
  const actions = (inSight) => ({
    key: "actions",
    phone: inSight ? "line" : undefined,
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
      {canDecide ? (
        <TabControls>
          <Button icon="plus" onClick={() => setWriting(true)}>
            Write a note
          </Button>
        </TabControls>
      ) : null}
      {notice || list.error ? (
        <p className="notice notice--error" role="alert">
          {notice?.text ?? list.error}
        </p>
      ) : null}
      <WithDetails label="What steps are given" details={settings ? <Rules projectId={projectId} settings={settings} /> : null}>
        <Section label="Notes" className="notes-tab" ref={root} tabIndex={-1}>
          <ControlLine label="Filter notes">
            <span className="control-line__label" aria-hidden="true">
              About
            </span>
            <FilterGroup label="About" options={FILTERS} chosen={filter} onChoose={setFilter} />
          </ControlLine>
          {waiting.length ? (
            <Group title="To decide" count={waiting.length} attention={canDecide}>
              {table("Notes to decide", waiting, canDecide ? [...columns, actions(true)] : columns)}
            </Group>
          ) : null}
          {kept.length ? (
            <Group title="Kept" count={kept.length}>
              {table("Kept notes", kept, canDecide ? [...columns.slice(0, 2), actions(false), ...columns.slice(2)] : columns)}
            </Group>
          ) : null}
          {list.data && !waiting.length && !kept.length ? (
            <p className="empty">{FILTERS.find((entry) => entry.key === filter).none}</p>
          ) : null}
          {earlier.length ? (
            <Group title="Earlier notes" count={earlier.length} note="discarded or ended" expanded={earlierOpen} onToggle={setEarlierShown}>
              {earlierOpen ? table("Earlier notes", earlier) : null}
            </Group>
          ) : null}
        </Section>
      </WithDetails>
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
