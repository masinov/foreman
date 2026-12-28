import React, { useState } from "react";

import { useApiClient, useDataRefresh } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { moveSprint } from "../../api/sprints";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { Figures } from "../../ui/Figures";
import { Section } from "../../ui/Section";
import { CellLine, Table } from "../../ui/Table";
import { plural } from "../../ui/format";
import { useToast } from "../../ui/Toast";
import { NewSprintDialog } from "./NewSprintDialog";

// Design README: planned sprints 5, with a way to see the rest.
export const PLANNED_CAP = 5;

const STATUSES = ["triage", "todo", "in_progress", "blocked", "done", "cancelled"];

/** How many tasks a sprint has, whatever became of them. */
export const tasksOf = (sprint) => STATUSES.reduce((sum, status) => sum + (sprint.task_counts?.[status] || 0), 0);

/**
 * The planned sprints in the order they will run, which a person can change,
 * and New sprint (docs/design/look/01-project.html). With one of them there is
 * nothing to reorder. A sprint is started, blocked and planned on its own page.
 */
export function PlannedSprints({ projectId, planned }) {
  const client = useApiClient();
  // The bar and the page list the sprints too, so a change to them reads everything again.
  const { refresh } = useDataRefresh();
  const { show } = useToast();
  const [creating, setCreating] = useState(false);
  const [all, setAll] = useState(false);
  const [moving, setMoving] = useState(false);
  const [error, setError] = useState(null);

  async function move(sprint, direction) {
    setMoving(true);
    setError(null);
    try {
      await moveSprint(client, sprint.id, direction);
      refresh();
    } catch (failure) {
      setError(errorSentence(failure));
    } finally {
      setMoving(false);
    }
  }

  const columns = [
    {
      key: "sprint",
      phone: "main",
      header: "Sprint",
      fill: true,
      render: (sprint) => (
        <CellLine title>
          <Link className="row-link" href={paths.sprint(sprint.id)} title={sprint.title}>
            {sprint.title}
          </Link>
        </CellLine>
      ),
    },
    planned.length > 1
      ? {
          key: "order",
          phone: "end",
          actions: true,
          header: "Order",
          render: (sprint) => {
            const index = planned.indexOf(sprint);
            return (
              <span className="sprints__move">
                <Button
                  variant="ghost"
                  small
                  icon="up"
                  iconOnly
                  disabled={moving || index === 0}
                  aria-label={`Move ${sprint.title} earlier`}
                  title="Run earlier"
                  onClick={() => move(sprint, "up")}
                />
                <Button
                  variant="ghost"
                  small
                  icon="down"
                  iconOnly
                  disabled={moving || index === planned.length - 1}
                  aria-label={`Move ${sprint.title} later`}
                  title="Run later"
                  onClick={() => move(sprint, "down")}
                />
              </span>
            );
          },
        }
      : null,
    { key: "tasks", header: "Tasks", numeric: true, track: "var(--sprint-figure-width)", render: (sprint) => <Figures quiet>{tasksOf(sprint) ? plural(tasksOf(sprint), "task") : "No tasks"}</Figures> },
    { key: "state", header: "State", numeric: true, track: "var(--sprint-figure-width)", render: () => <span className="quiet">Planned</span> },
  ].filter(Boolean);

  return (
    <Section
      id="planned-title"
      title="Next sprints"
      count={planned.length || undefined}
      actions={
        <Button small icon="plus" onClick={() => setCreating(true)}>
          New sprint
        </Button>
      }
    >
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : null}
      {planned.length ? (
        <Table caption="Next sprints" columns={columns} rows={all ? planned : planned.slice(0, PLANNED_CAP)} hideHeader className="sprints" />
      ) : (
        <p className="empty">No sprint is planned.</p>
      )}
      {planned.length > PLANNED_CAP ? (
        <Button variant="ghost" className="list-more expander" onClick={() => setAll((value) => !value)}>
          <Caret direction={all ? "up" : "down"} />
          {all ? "Show fewer" : `Show all ${planned.length} planned`}
        </Button>
      ) : null}
      <NewSprintDialog
        projectId={projectId}
        open={creating}
        onClose={() => setCreating(false)}
        onCreated={(sprint) => {
          setCreating(false);
          show(`${sprint?.title ?? "The sprint"} is planned, last in the queue.`);
          refresh();
        }}
      />
    </Section>
  );
}
