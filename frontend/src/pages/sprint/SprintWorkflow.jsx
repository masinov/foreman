import React, { useEffect, useMemo, useRef } from "react";

import { getSprintWorkflow, SPRINT_STATUSES } from "../../api/sprints";
import { getProjectSettings } from "../../api/projects";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Page } from "../../ui/Page";
import { Section } from "../../ui/Section";
import { Status } from "../../ui/Status";
import { formatDayTime, plural } from "../../ui/format";
import { shortOutcome } from "../settings/definitionWords";
import { stepLabel } from "../settings/workflowWords";
import { useGateDeciders } from "../settings/useGateDeciders";
import { TimelineRow } from "../task/TimelineRow";
import { commitWord, exitWords, timelineRows } from "../task/timelineWords";
import { capWords, CREATE_TASKS, pathOf, RUN_TASKS } from "../workflow/drawingWords";
import { WorkflowDrawing } from "../workflow/WorkflowDrawing";
import { shortDigest, StepsTable, WorkflowFacts } from "../workflow/WorkflowTables";
import { GROUPS, orderTasks, stageOf } from "./taskStage";

import "../../styles/task.css";
import "../../styles/timeline.css";
import "../../styles/workflow.css";

const CREATED = "tasks.created";
const RESULTS = new Set(["tests.result", "command.result"]);

const CHOSEN_BY = { sprint: "named by the sprint", project: "the project's" };

/** The start, a move from no step that says nothing more than the first visit does. */
const onlyStarts = (entry) => entry.kind === "move" && !entry.from_step && entry.to_step && entry.made_by !== "override" && !entry.conditions;

/** The rows of the sprint's visits, each visit with what its step is: a sprint's step may have no run to say it. */
function rowsOf({ entries, workflow }) {
  const roles = Object.fromEntries(workflow.steps.map((step) => [step.id, step.role]));
  return timelineRows(
    entries
      .filter((entry) => !onlyStarts(entry))
      .map((entry) => (entry.kind === "visit" ? { ...entry, role: roles[entry.step] } : entry)),
  );
}

const taskName = (task) => task.task_key || task.title;

/** In the visit the sprint is at: the tasks that run or wait for a person, and how many others are not finished. */
function Unfinished({ sprintId, tasks, engine }) {
  const open = orderTasks(tasks)
    .map((task) => ({ task, stage: stageOf(task, engine) }))
    .filter(({ stage }) => stage.group !== GROUPS.finished);
  const moving = open.filter(({ stage }) => stage.group !== GROUPS.queued);
  const queued = open.length - moving.length;
  if (!open.length) return null;
  return (
    <>
      {moving.length ? (
        <ul className="wf-tasks" aria-label="Tasks it is on">
          {moving.map(({ task, stage }) => (
            <li key={task.id} className="wf-tasks__item">
              <Link className="row-link" href={paths.task(task.id)}>
                {task.task_key ? <Figures quiet>{task.task_key}</Figures> : null} {task.title}
              </Link>
              {stage.step ? <span className="secondary">{stage.step}</span> : null}
              <span title={stage.title || undefined}>
                <Status tone={stage.tone}>{stage.status}</Status>
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {queued ? (
        <p className="timeline__detail">
          <Link className="wf-link" href={paths.sprint(sprintId)}>
            {plural(queued, "task")} still to run
          </Link>
        </p>
      ) : null}
    </>
  );
}

/** Every task a step created from a failure, latest first, with the failure and the check's last pass before it. */
function fixesOf(entries) {
  const facts = entries.flatMap((entry) => (entry.kind === "visit" ? [...entry.engine, ...entry.said] : entry.kind === "fact" ? [entry] : []));
  const results = facts.filter((fact) => RESULTS.has(fact.name));
  return facts
    .filter((fact) => fact.name === CREATED && fact.value.failed_step)
    .map((fact) => {
      const at = results.findIndex((result) => result.id === fact.value.failure_fact);
      const failure = results[at] ?? null;
      const passed = results
        .slice(0, Math.max(at, 0))
        .reverse()
        .find((result) => result.step === failure.step && result.value.exit_code === 0 && !result.value.timed_out);
      return { fact, failure, passed: passed ?? null };
    })
    .reverse();
}

function Fix({ fix, tasks }) {
  const { fact, failure, passed } = fix;
  const merges = fact.value.merges ?? [];
  return (
    <div className="wf-fix">
      {(fact.value.tasks ?? []).map((made) => {
        const task = tasks.find((item) => item.id === made.id);
        const stage = task ? stageOf(task) : null;
        return (
          <p key={made.id} className="wf-tasks__item">
            <Link className="row-link" href={paths.task(made.id)}>
              {made.key ? <Figures quiet>{made.key}</Figures> : null} {made.title}
            </Link>
            {stage?.step ? <span className="secondary">{stage.step}</span> : null}
            {stage ? <Status tone={stage.tone}>{stage.status}</Status> : null}
          </p>
        );
      })}
      <dl className="details-list">
        <div className="details-list__row">
          <dt>The failure</dt>
          <dd>
            {failure ? (
              <>
                <Mono>{failure.value.command}</Mono>, <span className="tone-failed">{exitWords(failure.value)}</span>, at{" "}
                <Mono title={failure.subject?.commit}>{commitWord(failure.subject?.commit)}</Mono>
              </>
            ) : (
              "Not on record"
            )}
          </dd>
        </div>
        {failure?.value.output_tail ? (
          <div className="details-list__row">
            <dt>The end of its output</dt>
            <dd>
              <pre className="run-output__text" tabIndex={0} aria-label="The end of its output">
                {failure.value.output_tail}
              </pre>
            </dd>
          </div>
        ) : null}
        <div className="details-list__row">
          <dt>Merges since it last passed</dt>
          <dd>
            {merges.length
              ? merges.map((merge, index) => {
                const task = tasks.find((item) => item.task_key === merge.task_key);
                return (
                  <React.Fragment key={`${merge.task_key}:${merge.sha}`}>
                    {index ? ", " : ""}
                    {task ? (
                      <Link className="wf-link" href={paths.task(task.id)}>
                        {merge.task_key}
                      </Link>
                    ) : (
                      merge.task_key
                    )}
                  </React.Fragment>
                );
              })
              : "None on record"}
            <span className="quiet">
              {"; "}
              {passed ? <>it last passed at <Mono>{commitWord(passed.subject?.commit)}</Mono></> : "it had not passed in this sprint"}
            </span>
          </dd>
        </div>
        <div className="details-list__row">
          <dt>Which let it in</dt>
          <dd className="secondary">Not said by the engine: whoever diagnoses the failure says it on a finding.</dd>
        </div>
      </dl>
    </div>
  );
}

/** Where the sprint is: its step and visit, and what brought it there. */
function whereWords({ step, visits }, rows, status) {
  if (!step) return status === SPRINT_STATUSES.completed ? "Finished" : "At no step";
  const seen = rows.filter((row) => row.kind === "visit").map((row) => row.visit);
  const before = seen[seen.length - 2];
  const after = before?.move_out;
  const role = before?.role ?? "";
  return [
    `${stepLabel(step)}, visit ${visits[step] ?? 1}`,
    after?.outcome ? `after ${stepLabel(before.step)}: ${after.made_by === "override" ? "a person's override" : shortOutcome(role, after.outcome)}` : "",
  ]
    .filter(Boolean)
    .join(", ");
}

/**
 * Checks and releases (docs/design/navigation-draft/11): the sprint's own
 * workflow drawn with the way the sprint has gone, where it is now, its
 * visits as a task's timeline, and what a failed check created. A sprint not
 * started yet shows the workflow it would get.
 */
export function SprintWorkflow({ sprint, tasks, engine }) {
  const read = useResource(["sprint-workflow", sprint.id], (client, options) => getSprintWorkflow(client, sprint.id, options));
  // Read again when the page read the sprint again (it was started or finished here).
  const reload = read.reload;
  const mounted = useRef(false);
  useEffect(() => {
    if (mounted.current) reload();
    mounted.current = true;
  }, [sprint, reload]);

  const data = read.data;
  const rows = useMemo(() => (data ? rowsOf(data) : []), [data]);
  const path = useMemo(() => (data?.instance ? pathOf(rows) : null), [data, rows]);
  const details = useMemo(() => {
    if (!data) return {};
    const counted = tasks.filter((task) => task.status !== "cancelled");
    const done = counted.filter((task) => task.status === "done").length;
    const words = {};
    for (const step of data.workflow.steps) {
      if (step.role === RUN_TASKS && counted.length) words[step.id] = `${done} of ${counted.length} done`;
      if (step.role === CREATE_TASKS) {
        const made = data.entries
          .filter((entry) => entry.kind === "visit" && entry.step === step.id)
          .flatMap((entry) => entry.engine.filter((fact) => fact.name === CREATED))
          .reduce((sum, fact) => sum + (fact.value.tasks ?? []).length, 0);
        if (made) words[step.id] = `${made} created`;
      }
    }
    return words;
  }, [data, tasks]);

  // Who answers its gate now is a setting; without it the drawing says it may be either.
  const settings = useResource(["project-settings", sprint.project_id], (client, options) => getProjectSettings(client, sprint.project_id, options));
  const decidedBy = useGateDeciders(settings.data?.effective);

  if (!data) {
    return read.error ? (
      <p className="notice notice--error" role="alert">
        {read.error}
      </p>
    ) : (
      <p className="notice">Loading the sprint's workflow…</p>
    );
  }

  const { workflow, instance } = data;
  const at = workflow.steps.find((step) => step.id === data.step) ?? null;
  const running = at?.role === RUN_TASKS ? tasks.filter((task) => stageOf(task, engine).tone === "running").map(taskName) : [];
  const runningWords = running.length > 2 ? `, running ${running.length} tasks` : running.length ? `, running ${running.join(", ")}` : "";
  const fixes = fixesOf(data.entries);
  const caps = workflow.steps.map((step) => [stepLabel(step.id), capWords(step).join(", ")]).filter(([, words]) => words);
  const chosen = instance ? CHOSEN_BY[instance.chosen_by] : "";
  const ended = sprint.status !== SPRINT_STATUSES.active;
  const last = rows[rows.length - 1];

  return (
    <Page>
      <Section>
        {read.error ? (
          <p className="notice notice--error" role="alert">
            {read.error}
          </p>
        ) : null}
        <WorkflowFacts
          rows={[
            ["Where it is", instance ? whereWords(data, rows, sprint.status) : sprint.status === SPRINT_STATUSES.planned ? "Not started" : "Not on record"],
            [
              "Workflow",
              <>
                {workflow.id} <Mono quiet>{shortDigest(workflow.digest)}</Mono>
                <span className="quiet">
                  {instance
                    ? `, pinned ${formatDayTime(instance.started_at)}${chosen ? `, ${chosen}` : ""}`
                    : sprint.status === SPRINT_STATUSES.planned
                      ? ", the one it would start with now"
                      : ", the one it ran through is not on record"}
                </span>
              </>,
            ],
          ]}
        />
        <WorkflowDrawing
          workflow={workflow}
          path={path}
          details={details}
          decidedBy={decidedBy}
          label={`The sprint's workflow ${workflow.id}${path ? ", with the way it has gone" : ""}`}
          pathWords="the way the sprint has gone"
          nowWords={at ? `now, visit ${data.visits[at.id] ?? 1}${runningWords}` : ""}
          notes={caps.map(([step, words]) => `${step}: ${words}`).join("; ")}
        />
      </Section>

      {instance ? (
        <>
          <Section id="sprint-visits" title="Its visits">
            {rows.length ? null : <p className="empty">No visit is on record.</p>}
          </Section>
          {rows.length ? (
            <ol className="timeline__rows" aria-label="Its visits">
              {rows.map((row) => (
                <TimelineRow
                  key={row.key}
                  row={row}
                  rows={rows}
                  ended={ended && row === last}
                  atNow={at?.role === RUN_TASKS ? <Unfinished sprintId={sprint.id} tasks={tasks} engine={engine} /> : null}
                />
              ))}
            </ol>
          ) : null}
        </>
      ) : null}

      {fixes.length ? (
        <Section
          id="sprint-fixes"
          title={fixes.length > 1 ? "The fix tasks the check created" : "The fix task the check created"}
        >
          {fixes.map((fix) => (
            <Fix key={fix.fact.id} fix={fix} tasks={tasks} />
          ))}
        </Section>
      ) : null}

      <Section id="sprint-steps" title="Steps">
        <StepsTable workflow={workflow} path={path} pathHeader="What the sprint did" decidedBy={decidedBy} />
      </Section>
    </Page>
  );
}
