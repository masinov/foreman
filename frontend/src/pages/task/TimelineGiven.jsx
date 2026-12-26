import React from "react";

import { getNote } from "../../api/notes";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Disclosure } from "../../ui/Disclosure";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Table } from "../../ui/Table";
import { formatDayTime, plural } from "../../ui/format";
import { Level } from "./TimelineFacts";
import { changeWords, digestWords, noteWords, partWords, visitName } from "./timelineWords";

/** A note a step was shown: its key, whether it was kept or only reported then, and its words. */
function Note({ projectId, id, givenAt }) {
  const { data: note, error } = useResource(["note", projectId, id], (client, options) => getNote(client, projectId, id, options));
  if (!note) {
    return (
      <span className="timeline__line">
        Note <Figures>{id}</Figures>
        {error ? <span className="quiet">, its words could not be read: {error}</span> : null}
      </span>
    );
  }
  const { kept, word, since } = noteWords(note, givenAt);
  return (
    <span className="timeline__line">
      Note {note.note_key ?? id}{" "}
      <span className={kept ? "timeline__note timeline__note--kept" : "timeline__note"}>{word}</span>
      {since ? <span className="quiet"> ({since})</span> : null} <span className="secondary">“{note.text}”</span>
    </span>
  );
}

/** The run whose words a part carries, by its visit where the timeline has it. */
function CarriedRun({ id, rows, task }) {
  const row = rows.find((item) => item.kind === "visit" && item.visit.runs.some((run) => run.id === id));
  return (
    <Link className="timeline__link" href={paths.taskRun(task.id, id)}>
      {row ? `From ${visitName(row.visit)}` : `From the run ${id}`}
    </Link>
  );
}

function Records({ part, rows, task, givenAt }) {
  const records = (part.records ?? []).filter((record) => record.kind !== "role");
  return records.map((record) => {
    if (record.kind === "note") return <Note key={record.id} projectId={task.project_id} id={record.id} givenAt={givenAt} />;
    if (record.kind === "run") return <span key={record.id} className="timeline__line"><CarriedRun id={record.id} rows={rows} task={task} /></span>;
    return (
      <span key={record.id} className="timeline__line">
        <Figures>{record.id}</Figures>
      </span>
    );
  });
}

function partColumns({ given, givenAt, rows, task }) {
  return [
    { key: "part", header: "Part", className: "timeline__part", render: (part) => partWords(part) },
    {
      key: "digest",
      header: "Digest",
      className: "timeline__digest",
      render: (part) => (
        <Mono quiet title={part.digest}>
          {digestWords(part.digest)}
        </Mono>
      ),
    },
    {
      key: "from",
      header: <span className="visually-hidden">Where it is from</span>,
      className: "secondary timeline__from",
      render: (part) => (
        <>
          {changeWords(part, given)}
          <Records part={part} rows={rows} task={task} givenAt={givenAt} />
        </>
      ),
    },
  ];
}

const SENT_WORDS = {
  prompt: "the prompt",
  fallback: "the whole prompt again, in a new session",
  resume_message: "a message to go on",
};

/** What a visit's other runs were given, what was sent after a hand-over, and what a worker says it added. */
function Later({ visit }) {
  const lines = [];
  visit.runs.forEach((run, index) => {
    run.given.forEach((fact, turn) => {
      if (run.id === visit.given.run_id && turn === run.given.length - 1) return;
      const names = (fact.value.parts ?? []).filter((part) => part.size).map((part) => partWords(part).toLowerCase());
      lines.push(
        <li key={fact.id}>
          Run {index + 1}, {formatDayTime(fact.at)}: {fact.value.resumes_session ? "a message to its session" : "a prompt"} of {names.join(", ") || "no parts"}
        </li>,
      );
    });
    for (const fact of run.sent) {
      const attempts = (fact.value.attempts ?? []).map((attempt) => `attempt ${attempt.attempt}, ${SENT_WORDS[attempt.sends] ?? attempt.sends}`);
      lines.push(<li key={fact.id}>Sent to run {index + 1}: {attempts.join("; ")}</li>);
    }
    for (const fact of run.added) {
      const names = (fact.value.added ?? []).map((part) => partWords(part).toLowerCase());
      lines.push(
        <li key={fact.id}>
          <Level level={fact.level} /> it added to run {index + 1}: {names.join(", ") || "nothing"}
        </li>,
      );
    }
  });
  return lines.length ? <ul className="timeline__later">{lines}</ul> : null;
}

/**
 * What the step was given before and not now: the names gone, and the parts
 * now empty. One that was empty then too was given neither time.
 */
function missing(given, rows) {
  const before = rows.find((row) => row.kind === "visit" && row.visit.given?.run_id === given.compared_with_run)?.visit.given.parts ?? [];
  const wasEmpty = new Set(before.filter((part) => !part.size).map((part) => part.name));
  const emptied = given.parts.filter((part) => !part.size && part.change === "changed").map((part) => part.name);
  return [...given.removed, ...emptied].filter((name) => !wasEmpty.has(name));
}

function Opened({ visit, rows, task }) {
  const { given } = visit;
  const run = visit.runs.find((item) => item.id === given.run_id);
  const fact = run?.given[run.given.length - 1];
  const files = fact?.value.files ?? [];
  // A part of size 0 was given nothing.
  const parts = given.parts.filter((part) => part.size);
  const gone = given.compared_with_visit === null ? [] : missing(given, rows);
  return (
    <>
      <Table
        caption="What it was given"
        columns={partColumns({ given, givenAt: fact?.at, rows, task })}
        rows={parts.map((part, index) => ({ ...part, key: `${part.name}-${index}` }))}
        rowKey={(part) => part.key}
        className="timeline__parts"
      />
      {gone.length ? (
        <p className="timeline__about">
          Given at visit {given.compared_with_visit} and not here: {gone.map((name) => partWords({ name }).toLowerCase()).join(", ")}.
        </p>
      ) : null}
      {given.compared_with_visit === null && visit.visit !== 1 ? (
        <p className="timeline__about">No earlier hand-over of this step is on record to compare it with.</p>
      ) : null}
      {given.read_from === "fallback" ? (
        <p className="timeline__about">It went on in the session it had; this is the whole prompt it would have started with.</p>
      ) : null}
      {files.length ? (
        <p className="timeline__about">
          {plural(files.length, "file")} to read: <Mono>{files.map((file) => file.path).join(", ")}</Mono>
        </p>
      ) : null}
      <Later visit={visit} />
    </>
  );
}

/** What a visit was given, folded: the parts are drawn, and its notes read, only when someone opens it. */
export function Given({ visit, rows, task }) {
  const count = visit.given.parts.filter((part) => part.size).length;
  return (
    <Disclosure
      className="timeline__more"
      summary={
        <span>
          What it was given, {plural(count, "part")}
          <span className="visually-hidden"> to {visitName(visit)}</span>
        </span>
      }
    >
      <div className="timeline__given">
        <Opened visit={visit} rows={rows} task={task} />
      </div>
    </Disclosure>
  );
}
