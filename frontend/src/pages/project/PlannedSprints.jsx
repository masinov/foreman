import React, { useState } from "react";

import { useApiClient, useDataRefresh } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { moveSprint } from "../../api/sprints";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { useToast } from "../../ui/Toast";
import { DetailsGroup } from "../../ui/WithDetails";
import { plural } from "../../ui/format";
import { NewSprintDialog } from "./NewSprintDialog";

// Design README: planned sprints 5, with a way to see the rest.
export const PLANNED_CAP = 5;

const STATUSES = ["triage", "todo", "in_progress", "blocked", "done", "cancelled"];

/** How many tasks a sprint has, whatever became of them. */
export const tasksOf = (sprint) => STATUSES.reduce((sum, status) => sum + (sprint.task_counts?.[status] || 0), 0);

/**
 * The planned sprints in the order they will run, which a person can change,
 * each with its goal, and New sprint (docs/design/look/01-project.html). The
 * project's page alone has them. With one of them there is nothing to reorder.
 * A sprint is started, blocked and planned on its own page.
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

  const shown = all ? planned : planned.slice(0, PLANNED_CAP);
  return (
    <DetailsGroup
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
        <ol className="aside-list" aria-label="Next sprints">
          {shown.map((sprint, index) => (
            <li key={sprint.id} className="aside-list__item sprint-line">
              <div className="aside-list__line">
                <Link className="row-link sprint-line__title" href={paths.sprint(sprint.id)}>
                  {sprint.title}
                </Link>
                {planned.length > 1 ? (
                  <span className="sprint-line__move">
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
                ) : null}
              </div>
              {sprint.goal ? <p className="sprint-line__goal">{sprint.goal}</p> : null}
              <p className="cell-under">{tasksOf(sprint) ? plural(tasksOf(sprint), "task") : "No tasks"}</p>
            </li>
          ))}
        </ol>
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
    </DetailsGroup>
  );
}
