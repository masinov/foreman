import React, { useLayoutEffect, useRef, useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { reorderTask } from "../../api/tasks";
import { paths } from "../../app/paths";
import { Button } from "../../ui/Button";
import { Figures } from "../../ui/Figures";
import { LinesChanged } from "../../ui/LinesChanged";
import { Section } from "../../ui/Section";
import { Spend } from "../../ui/Spend";
import { CellLine, Table, TITLE_FIRST } from "../../ui/Table";
import { formatDayTime, formatNear, formatTook, ordinal, upperFirst } from "../../ui/format";
import { waitWords } from "../shared/doingWords";
import { finishedByHand } from "../shared/finishWords";
import { listParts, stateOf } from "./taskStage";
import { TaskTitle, typeColumn, underWayColumns } from "./underWay";

// The lists stand under one another, so what they share has one width in all of them.
const TRACKS = {
  state: "minmax(var(--task-state-width), max-content)",
  key: "minmax(var(--task-key-width), max-content)",
  // What the titles leave is shared by these two.
  type: "minmax(var(--task-type-width), 1fr)",
  machine: "minmax(var(--task-machine-width), 1fr)",
  took: "minmax(var(--task-took-width), max-content)",
  spend: "minmax(var(--task-spend-width), max-content)",
};

const keyColumn = { key: "key", header: "Key", track: TRACKS.key, render: (task) => <Figures quiet>{task.task_key || "—"}</Figures> };
const titleColumn = (render) => ({ key: "title", phone: "main", header: "Task", track: TITLE_FIRST, render });
const hrefOf = (task) => paths.task(task.id);

/**
 * The tasks not started, in the order they run, and what each waits for. With
 * Change order each has two buttons, one place sooner or later. The moved row
 * keeps the focus, so the keyboard can go on with it, and its new place is said.
 */
function ToDo({ tasks, source, engine, onReordered }) {
  const client = useApiClient();
  const root = useRef(null);
  const [ordering, setOrdering] = useState(false);
  const [order, setOrder] = useState(null);
  const [moving, setMoving] = useState(false);
  const [error, setError] = useState(null);
  const [moved, setMoved] = useState(null);

  // The order the server answered with holds until the tasks (`source`) are read again.
  const [read, setRead] = useState(source);
  if (read !== source) {
    setRead(source);
    setOrder(null);
  }
  const placeOf = (task) => order?.indexOf(task.id) ?? 0;
  const rows = order ? [...tasks].sort((a, b) => placeOf(a) - placeOf(b)) : tasks;
  // A request nobody accepted yet is not in the order.
  const inOrder = rows.filter((task) => task.status === "todo");
  const place = (task) => inOrder.indexOf(task) + 1;
  const canOrder = inOrder.length > 1;

  // Moving a row takes its button out of the page for a moment, and the focus with it.
  useLayoutEffect(() => {
    if (!moved) return;
    const buttons = [...(root.current?.querySelectorAll(`[data-moves="${CSS.escape(moved.id)}"]`) ?? [])];
    const same = buttons.find((button) => button.dataset.direction === moved.direction);
    (same?.getAttribute("aria-disabled") === "true" ? buttons.find((button) => button !== same) : same)?.focus();
  }, [moved]);

  async function move(task, direction) {
    if (moving) return;
    setMoving(true);
    setError(null);
    try {
      const { todo_order: now } = await reorderTask(client, task.id, direction);
      setOrder(now);
      setMoved({ id: task.id, direction, said: `${task.task_key || task.title} is ${ordinal(now.indexOf(task.id) + 1)} of ${now.length}` });
      onReordered();
    } catch (failure) {
      setError(errorSentence(failure));
    } finally {
      setMoving(false);
    }
  }

  const mover = (task, direction, words, atEnd) => (
    <Button
      variant="ghost"
      iconOnly
      icon={direction}
      data-moves={task.id}
      data-direction={direction}
      // Still in the page's order where it can do nothing, so that the focus is not lost at the list's end.
      aria-disabled={atEnd || undefined}
      aria-label={`Move ${task.task_key || task.title} ${words}`}
      onClick={() => (atEnd ? undefined : move(task, direction))}
    />
  );

  const columns = [
    { key: "place", header: "Place", track: TRACKS.state, render: (task) => (place(task) ? <Figures quiet>{ordinal(place(task))}</Figures> : null) },
    keyColumn,
    titleColumn((task) => <TaskTitle task={task} />),
    typeColumn(TRACKS.type),
    {
      key: "wait",
      header: "Waits for",
      // Over what the other lists have there, so that the types stand under one another.
      track: TRACKS.machine,
      span: () => (ordering ? 2 : 3),
      render: (task) => {
        const words = upperFirst(waitWords(task, engine));
        const { tone, title } = stateOf(task, engine);
        return (
          <CellLine className="task-list__wait">
            <span className={tone === "idle" ? "cell-line__text" : `cell-line__text tone-${tone}`} title={title || words || undefined}>
              {words}
            </span>
          </CellLine>
        );
      },
    },
    { key: "took", header: "Took", track: TRACKS.took, render: () => null },
    ordering
      ? {
          key: "order",
          track: TRACKS.spend,
          phone: "end",
          atEnd: true,
          header: "Order",
          render: (task) =>
            place(task) ? (
              <span className="task-list__move">
                {mover(task, "up", "sooner", place(task) === 1)}
                {mover(task, "down", "later", place(task) === inOrder.length)}
              </span>
            ) : null,
        }
      : { key: "spend", header: "Spend", track: TRACKS.spend, render: () => null },
  ];

  return (
    <>
      <Section
        ref={root}
        id="to-do-title"
        title="To do"
        count={tasks.length}
        actions={
          canOrder ? (
            <Button icon="updown" aria-pressed={ordering} onClick={() => setOrdering(!ordering)}>
              Change order
            </Button>
          ) : null
        }
      >
        {error ? (
          <p className="notice notice--error" role="alert">
            {error}
          </p>
        ) : null}
        <Table caption="To do" columns={columns} rows={rows} rowHref={hrefOf} hideHeader className="task-list" />
      </Section>
      <p className="visually-hidden" aria-live="polite">
        {moved?.said}
      </p>
    </>
  );
}

/** How a person finished it, where Foreman did not: "merged by hand by ada", with their reason on hover. */
function ByHand({ task }) {
  const hand = finishedByHand(task);
  if (!hand) return null;
  const why = String(task.finished.reason || "").trim();
  return (
    <span className="quiet" title={why ? `${hand.sentence} ${why}` : hand.sentence}>
      {hand.who ? `${hand.how} by ${hand.who}` : hand.how}
    </span>
  );
}

const DONE = [
  {
    key: "at",
    phone: "beside",
    header: "Merged",
    track: TRACKS.state,
    render: (task) => (
      <Figures quiet title={formatDayTime(task.finished?.at)}>
        {formatNear(task.finished?.at)}
      </Figures>
    ),
  },
  keyColumn,
  titleColumn((task) => <TaskTitle task={task} after={<ByHand task={task} />} />),
  typeColumn(TRACKS.type),
  { key: "lines", header: "Lines", track: TRACKS.machine, render: (task) => (task.lines ? <LinesChanged {...task.lines} /> : null) },
  { key: "took", header: "Took", numeric: true, track: TRACKS.took, render: (task) => <Figures quiet>{formatTook(task.took_ms)}</Figures> },
  { key: "spend", header: "Spend", numeric: true, track: TRACKS.spend, render: (task) => <Spend amount={task.totals?.total_cost_usd} where="row" quiet /> },
];

const CANCELLED = [
  { key: "place", header: "Status", track: TRACKS.state, render: () => null },
  keyColumn,
  titleColumn((task) => <TaskTitle task={task} />),
  typeColumn(TRACKS.type),
  // Nothing merged: these hold the room they have in the lists above.
  { key: "lines", header: "Lines", track: TRACKS.machine, render: () => null },
  { key: "took", header: "Took", numeric: true, track: TRACKS.took, render: () => null },
  { key: "spend", header: "Spend", numeric: true, track: TRACKS.spend, render: (task) => <Spend amount={task.totals?.total_cost_usd} where="row" quiet /> },
];

const isFinished = () => true;

/**
 * The sprint's tasks in three lists (docs/design/look/02-sprint.html): under way,
 * two lines each; to do, in the order they run; and done, the latest first. A
 * list with no task is not there, and cancelled ones have a list of their own.
 */
export function TaskList({ tasks, engine, onReordered }) {
  const { underWay, toDo, done, cancelled } = listParts(tasks, engine);
  return (
    <>
      {underWay.length ? (
        <Section id="under-way-title" title="Under way" count={underWay.length}>
          <Table caption="Under way" columns={underWayColumns(engine, TRACKS)} rows={underWay} rowHref={hrefOf} running={(task) => stateOf(task, engine).tone === "running"} hideHeader className="under-way task-list" />
        </Section>
      ) : null}
      {toDo.length ? <ToDo tasks={toDo} source={tasks} engine={engine} onReordered={onReordered} /> : null}
      {done.length ? (
        <Section id="done-title" title="Done" count={done.length}>
          <Table caption="Done" columns={DONE} rows={done} rowHref={hrefOf} finished={isFinished} hideHeader className="task-list task-list--done" />
        </Section>
      ) : null}
      {cancelled.length ? (
        <Section id="cancelled-title" title="Cancelled" count={cancelled.length}>
          <Table caption="Cancelled" columns={CANCELLED} rows={cancelled} rowHref={hrefOf} finished={isFinished} hideHeader className="task-list" />
        </Section>
      ) : null}
    </>
  );
}
