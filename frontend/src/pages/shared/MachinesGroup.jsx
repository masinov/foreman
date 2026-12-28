import React from "react";

import { listMachines } from "../../api/machines";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Status } from "../../ui/Status";
import { DetailsGroup } from "../../ui/WithDetails";
import { formatNear, humanize, plural } from "../../ui/format";
import { NOT_SEEN_MS } from "../machines/workerWords";

/** "at 10:38", "yesterday", "on 4 Dec". */
function whenWords(timestamp) {
  const near = formatNear(timestamp);
  return near === "Yesterday" ? "yesterday" : `${near.includes(":") ? "at" : "on"} ${near}`;
}

/** What a machine does now, in a word: what it runs, that it is free, or that it does not answer. */
function machineState(machine, now = Date.now()) {
  if (machine.kind === "worker" && !(now - new Date(machine.last_seen_at ?? NaN) < NOT_SEEN_MS)) return { tone: "failed", words: "Not seen" };
  if (machine.steps.length) return { tone: "idle", words: plural(machine.steps.length, "step") };
  return { tone: "idle", words: machine.working ? "Free" : "No worker" };
}

/** The steps a machine runs, each by its task's key; those of a project the reader does not see are only counted. */
function Steps({ steps }) {
  const named = steps.filter((step) => step.task_id);
  return named.map((step, index) => (
    <React.Fragment key={step.task_id}>
      {index ? ", " : ""}
      <Link className="row-link" href={paths.task(step.task_id)}>
        {step.task_key || "Task"}
      </Link>
      {step.step ? ` ${humanize(step.step)}` : ""}
    </React.Fragment>
  ));
}

/**
 * The machines that run steps, in the details column
 * (docs/design/look/10-workspace.html and 01-project.html): this server and the
 * workers, what each runs, and which do not answer. With `projectId`, those
 * that work for it. `resources` is the page that has the rest of them.
 */
export function MachinesGroup({ title, projectId = null, resources = null }) {
  const { data: machines, error } = useResource(["machines", projectId], (client, options) => listMachines(client, { projectId, ...options }));
  if (!machines && !error) return null;
  return (
    <DetailsGroup
      title={title}
      count={projectId ? undefined : machines?.length}
      actions={resources ? <Link className="band-link" href={resources}>Resources</Link> : null}
    >
      {error ? (
        <p className="notice notice--error" role="alert">
          {error}
        </p>
      ) : (
        <ul className="aside-list">
          {machines.map((machine) => {
            const { tone, words } = machineState(machine);
            const lost = tone === "failed";
            return (
              <li key={machine.name ?? "server"} className="aside-list__item">
                <div className="aside-list__line">
                  <span className="aside-list__name">{machine.name ?? "This server"}</span>
                  <Status tone={tone}>{words}</Status>
                </div>
                {lost ? (
                  <p className="cell-under">{machine.last_seen_at ? `Last answer ${whenWords(machine.last_seen_at)}` : "Never answered"}</p>
                ) : null}
                {machine.steps.some((step) => step.task_id) ? (
                  <p className="cell-under">
                    <Steps steps={machine.steps} />
                  </p>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
    </DetailsGroup>
  );
}
