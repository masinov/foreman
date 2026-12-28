import React, { useState } from "react";

import { getProjectWorkflow } from "../../api/projects";
import { getSprint } from "../../api/sprints";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { LinesChanged } from "../../ui/LinesChanged";
import { LongText } from "../../ui/LongText";
import { Markdown } from "../../ui/Markdown";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { DetailsGroup, DetailsList, WithDetails } from "../../ui/WithDetails";
import { Status } from "../../ui/Status";
import { Table } from "../../ui/Table";
import { formatDay, formatSince, formatTokens, formatWhen, humanize, plural, shortSha } from "../../ui/format";
import { Spend } from "../../ui/Spend";
import { severityAndState } from "../shared/findingWords";
import { finishedByHand } from "../shared/finishWords";
import { nowWords, waitWords } from "../shared/doingWords";
import { upperFirst, whereWords } from "../shared/resourceWords";
import { useProjectEngine } from "../shared/useProjectEngine";
import { restartWait, stageOf } from "../sprint/taskStage";
import { machineOf } from "../sprint/underWay";
import { Criteria } from "./Criteria";
import { DetailRefs } from "./DetailRefs";
import { Overrides } from "./Overrides";
import { Responsible } from "./Responsible";
import { Plan } from "./Plan";
import { RestsOn } from "./RestsOn";
import { filedBy, stepRows, whoDecides } from "./taskWords";

// Of a task tried many times, the latest rows; the ones before them are one press away.
export const STEPS_SHOWN = 12;

// A description longer than this is folded, with a way to open it.
const DESCRIPTION_LINES = 24;

// An agent says what it does in a sentence or in a page.
const DOING_LINES = 3;

const lowerFirst = (text) => text.charAt(0).toLowerCase() + text.slice(1);

/** Whether a row of Steps is something that ran or runs, and not a step ahead or gone past. */
const isRun = (row) => row.stage === "here" || row.stage === "ended";

/** How a step's result is drawn: colour only where the task is, or where it failed. What is over is secondary text. */
function resultClass({ stage, result }) {
  if (stage === "here" && result.tone !== "idle") return `status status--${result.tone}`;
  if (stage === "ended") return result.tone === "failed" ? "status status--failed" : "secondary";
  return "quiet";
}

/** What the task did, attempt by attempt, where it is and what is ahead of it. */
function Steps({ task, workflow, checks }) {
  const [all, setAll] = useState(false);
  const engine = useProjectEngine(task.project_id);
  const rows = workflow.data ? stepRows(task, workflow.data, engine, checks) : [];
  const earlier = Math.max(0, rows.length - STEPS_SHOWN);
  const reached = rows.filter((row) => row.stage === "here" || row.stage === "ended").length;
  const columns = [
    {
      key: "step",
      header: "Step",
      className: "task-steps__step",
      track: "minmax(var(--steps-step-width), 0.8fr)",
      render: (row) => <span className={isRun(row) ? undefined : "quiet"}>{row.label}</span>,
    },
    {
      key: "result",
      header: "Result",
      phone: "value",
      className: "task-steps__result",
      track: "minmax(var(--column-min-width), 0.8fr)",
      render: (row) =>
        row.result.word || row.result.sha ? (
          <span className={resultClass(row)} title={row.result.title || undefined}>
            {row.result.word}
            {row.result.sha ? (
              <>
                {" "}
                <Mono>{row.result.sha}</Mono>
              </>
            ) : null}
          </span>
        ) : null,
    },
    {
      key: "by",
      header: "By",
      className: "task-steps__by",
      track: "minmax(var(--steps-by-width), 0.7fr)",
      render: (row) => (row.by ? <span className={isRun(row) ? "secondary" : "quiet"} title={row.byTitle || undefined}>{row.by}</span> : null),
    },
    { key: "took", header: "Took", numeric: true, phone: "end", track: "minmax(var(--steps-took-width), 0.3fr)", render: (row) => (row.took ? <Figures quiet>{row.took}</Figures> : null) },
    {
      key: "spend",
      header: "Spend",
      numeric: true,
      track: "minmax(var(--steps-spend-width), 0.4fr)",
      render: (row) => (Number(row.cost) ? <Spend amount={row.cost} where="row" quiet /> : null),
    },
  ];
  return (
    <Section
      id="task-steps"
      title="Steps"
      count={rows.length ? `${reached} of ${rows.length}` : undefined}
      actions={
        earlier ? (
          <Button small variant="ghost" className="expander" aria-expanded={all} onClick={() => setAll(!all)}>
            <Caret direction={all ? "up" : "down"} />
            {all ? "Show only the latest" : `Show the ${earlier} earlier`}
          </Button>
        ) : null
      }
    >
      {workflow.error ? (
        <p className="notice notice--error" role="alert">
          {workflow.error}
        </p>
      ) : null}
      {workflow.data ? <Table caption="Steps" className="task-steps" phoneRows="labels" columns={columns} rows={all ? rows : rows.slice(earlier)} hideHeader /> : null}
    </Section>
  );
}

function SprintLink({ task }) {
  const sprint = useResource(
    ["sprint", task.sprint_id],
    (client, options) => getSprint(client, task.sprint_id, options),
    { enabled: Boolean(task.sprint_id) && !task.in_backlog },
  );
  if (task.in_backlog) return <Link href={paths.projectBacklog(task.project_id)}>Backlog</Link>;
  if (!task.sprint_id) return null;
  return <Link href={paths.sprint(task.sprint_id)}>{sprint.data?.title || task.sprint_id}</Link>;
}

/** Tasks this one waits for, or that wait for it: each a link, saying whether it is finished. */
function Dependencies({ items, engine }) {
  return (
    <DetailRefs
      items={items.map((item) =>
        item.title
          ? {
              id: item.id,
              name: item.task_key || item.title,
              href: paths.task(item.id),
              label: item.task_key ? item.title : "",
              state: item.status === "done" ? "done" : lowerFirst(stageOf(item, engine).word),
              title: item.task_key ? item.title : "",
            }
          : { id: item.id, name: <span className="quiet">A task that no longer exists</span> },
      )}
    />
  );
}

/** What was filed, side by side: the description, and the acceptance criteria with what a review said of each. */
function Filed({ task, checks, onChanged }) {
  return (
    <div className="task-filed">
      <Section id="task-description" title="Description">
        {task.description ? (
          <LongText className="task-text" lines={DESCRIPTION_LINES}>
            <Markdown text={task.description} />
          </LongText>
        ) : (
          <p className="empty">No description was filed.</p>
        )}
      </Section>
      <Criteria task={task} checks={checks} onChanged={onChanged} />
    </div>
  );
}

/** The step that runs now: where, since when, and what it does or waits for. */
function Now({ task }) {
  const engine = useProjectEngine(task.project_id);
  const stage = stageOf(task, engine);
  const { queued, started_at: started } = task.running;
  const ago = formatSince(started);
  const waits = waitWords(task, engine);
  const doing = nowWords(task, engine);
  const since = ago === "now" ? "just now" : /min|h$/.test(ago) ? `${ago} ago` : "";
  return (
    <DetailsGroup id="task-now" title="Now" actions={<Status tone={stage.tone}>{stage.status === "Running" ? stage.step : `${stage.status} at ${stage.step}`}</Status>}>
      <DetailsList
        rows={[
          queued ? null : { key: "on", term: "On", value: machineOf(task) },
          { key: "started", term: queued ? "Sent" : "Started", value: <Figures>{[formatWhen(queued?.since ?? started), queued ? "" : since].filter(Boolean).join(", ")}</Figures> },
          doing
            ? {
                key: "doing",
                term: waits ? "Waits" : "Doing",
                value: (
                  <LongText lines={DOING_LINES}>{upperFirst(doing)}</LongText>
                ),
              }
            : null,
        ]}
      />
    </DetailsGroup>
  );
}

/** "while working on FOR-12": the task an agent filed this from, linked. */
function FiledFrom({ from }) {
  if (!from.exists) return <> while working on a task that no longer exists</>;
  const label = from.task_key || from.task_id;
  const href = from.run_id ? paths.taskRun(from.task_id, from.run_id) : paths.taskActivity(from.task_id);
  return (
    <>
      {" while working on "}
      <Link className="row-link" href={href}>
        <Figures quiet>{label}</Figures>
      </Link>
    </>
  );
}

/** What the task waits for before it runs, where its status does not say it. */
function waitLine(task, stage, engine) {
  if (stage.wait) return stage.wait.text;
  const starting = task.status === "todo" && !task.in_backlog && !task.waits_for?.length && !restartWait(task);
  if (task.running || !(task.status === "in_progress" || starting)) return "";
  const words = waitWords(task, engine);
  return words === "runs next" ? "" : upperFirst(words);
}

/** The branch and the commit it is at. */
function Branch({ task, commit }) {
  if (!task.branch_name) return <span className="quiet">None yet</span>;
  return (
    <>
      <Mono className="task-details__branch">{task.branch_name}</Mono>
      {commit ? (
        <>
          {" "}
          at <Mono>{commit}</Mono>
        </>
      ) : null}
    </>
  );
}

/** The task's facts, and what it fixes, reported and made. */
function Details({ task, checks, changes, workflow, onChanged }) {
  const usage = task.totals?.token_usage ?? {};
  const engine = useProjectEngine(task.project_id);
  const stage = stageOf(task, engine);
  const deciders = whoDecides(task, workflow.data);
  const who = filedBy(task);
  const when = formatDay(task.created_at);
  // A person who finished it by hand: merged, or closed without a merge (`finished`).
  const hand = finishedByHand(task);
  const wait = waitLine(task, stage, engine);
  const commit = shortSha(changes?.head?.sha || checks?.facts?.tests?.head_sha);
  const totals = changes?.totals;
  const unknown = new Set(task.unknown_labels ?? []);
  const labels = (task.labels ?? []).map((name) => (unknown.has(name) ? `${name} (unknown)` : name));
  const facts = [
    // Now says a step that runs, and only that it runs.
    task.running && stage.status === "Running" ? null : {
      key: "stage",
      term: "Status",
      value: (
        <>
          <span className="task-details__status" title={stage.wait ? undefined : stage.title || undefined}>
            <Status tone={stage.tone}>{stage.status}</Status> {stage.step ? <span className="secondary">{stage.step}</span> : null}
          </span>
          {wait ? <span className="task-details__wait">{wait}</span> : null}
        </>
      ),
    },
    restartWait(task) ? { key: "waits", term: "Waits", value: restartWait(task) } : null,
    hand
      ? {
          key: "closed",
          term: hand.term,
          value: (
            <>
              {hand.detail}
              {task.finished.reason ? <span className="secondary"> {task.finished.reason}</span> : null}
            </>
          ),
        }
      : null,
    task.task_key ? { key: "key", term: "Key", value: <Figures>{task.task_key}</Figures> } : null,
    { key: "sprint", term: "Sprint", value: <SprintLink task={task} /> },
    task.task_type ? { key: "type", term: "Type", value: humanize(task.task_type) } : null,
    task.priority ? { key: "priority", term: "Priority", value: <Figures>{task.priority}</Figures> } : null,
    labels.length ? { key: "labels", term: "Labels", value: labels.join(", ") } : null,
    task.dependencies?.length
      ? { key: "depends", term: "Depends on", value: <Dependencies items={task.dependencies} engine={engine} /> }
      : null,
    // What waits for it: what holding it holds too (ADR-0043).
    task.needed_by?.length
      ? { key: "needed", term: "Needed by", value: <Dependencies items={task.needed_by} engine={engine} /> }
      : null,
    { key: "branch", term: "Branch", value: <Branch task={task} commit={commit} /> },
    totals?.files
      ? {
          key: "changed",
          term: "Changed",
          value: (
            <>
              <LinesChanged added={totals.added} removed={totals.deleted} /> in {plural(totals.files, "file")}
            </>
          ),
        }
      : null,
    { key: "spend", term: "Spend", value: <Spend amount={task.totals?.total_cost_usd} /> },
    usage.input || usage.output || usage.cache_read
      ? {
          key: "tokens",
          term: "Tokens",
          value: (
            <Figures>
              {`${formatTokens(usage.input)} in, ${formatTokens(usage.output)} out, ${formatTokens(usage.cache_read)} cached`}
            </Figures>
          ),
        }
      : null,
    { key: "responsible", term: "Responsible", value: <Responsible task={task} onChanged={onChanged} /> },
    {
      key: "filed",
      term: "Filed by",
      value:
        who || when ? (
          <>
            {who}
            {task.filed_from ? <FiledFrom from={task.filed_from} /> : null}
            {when ? `${who || task.filed_from ? " " : ""}on ${when}` : ""}
          </>
        ) : null,
    },
    { key: "workflow", term: "Workflow", value: workflow.data ? workflow.data.name || workflow.data.id : null },
    {
      key: "decides",
      term: "Who decides",
      value: deciders.length ? (
        <ul className="task-details__list">
          {deciders.map((item) => (
            <li key={item.key}>
              {item.text} <span className="quiet">({item.source})</span>
            </li>
          ))}
        </ul>
      ) : null,
    },
    // A working copy exists while the task is worked on; none says nothing.
    task.worktree_path
      ? { key: "copy", term: "Working copy", value: <Mono className="task-details__branch">{task.worktree_path}</Mono> }
      : null,
    // A finished task's copy that was not removed, for what only it holds.
    task.worktree_kept
      ? { key: "copy-kept", term: "Copy kept", value: `It holds ${task.worktree_kept.holds}. Save what you want from it, then remove unused working copies in Settings.` }
      : null,
    task.assigned_role ? { key: "role", term: "Last role", value: humanize(task.assigned_role) } : null,
  ];
  // What it fixes, reported and made has long names: each a group of its own, with the column's whole width.
  const groups = [
    { id: "task-fixes", title: "Fixes findings", items: task.findings, refs: findingRefs },
    { id: "task-reported", title: "Findings reported", items: task.reported_findings, refs: findingRefs },
    // What it made outside the repository and is still recorded, also once the task is finished.
    { id: "task-resources", title: "Resources made", items: task.resources_made, refs: resourceRefs },
  ].filter((group) => group.items?.length);

  return (
    <>
      <DetailsGroup id="task-details" title="Task">
        <DetailsList rows={facts.filter((row) => row && row.value !== null)} />
      </DetailsGroup>
      {groups.map((group) => (
        <DetailsGroup key={group.id} id={group.id} title={group.title} count={group.items.length}>
          <DetailRefs fold items={group.refs(task.project_id, group.items)} />
        </DetailsGroup>
      ))}
    </>
  );
}

/** Findings fixed by or reported on this task, each linked to the Findings tab. */
function findingRefs(projectId, items) {
  return items.map((item) => ({
    id: item.id,
    name: item.finding_key,
    href: paths.projectFindings(projectId, { finding: item.finding_key }),
    label: item.title,
    state: severityAndState(item),
    title: item.title,
  }));
}

/** The resources this task made that are still recorded, each with how to remove it. */
function resourceRefs(projectId, items) {
  return items.map((item, index) =>
    item.another_project
      ? { id: item.id ?? `other-${index}`, name: <span className="quiet">A resource of another project</span> }
      : {
          id: item.id ?? `other-${index}`,
          name: item.name,
          href: item.in_project ? paths.projectResource(projectId, item) : null,
          state: item.waits_confirmation ? "not confirmed" : "",
          title: whereWords(item),
          more: (
            <p className="quiet">
              To remove it: <span className="task-details__lines">{item.remove_how_words}</span>
            </p>
          ),
        },
  );
}

/**
 * Overview (docs/design/look/04-task.html): the steps over the main column,
 * under them the description and the criteria side by side, then the documents
 * the task rests on; beside them the step that runs now, the task's facts, its
 * findings and its own settings. Checks have their own tab (owner, 2026-11-22).
 */
export function OverviewTab({ task, checks, changes, changed }) {
  const workflow = useResource(
    ["workflow", task.project_id],
    (client, options) => getProjectWorkflow(client, task.project_id, options),
    { enabled: Boolean(task.project_id) },
  );
  // Nothing reads guidance or an override once the task is finished.
  const finished = task.status === "done" || task.status === "cancelled";
  return (
    <WithDetails
      className="task-overview"
      label="Now, details and overrides"
      first={task.running ? <Now task={task} /> : null}
      details={
        <>
          <Details task={task} checks={checks?.data} changes={changes?.data} workflow={workflow} onChanged={changed} />
          {finished ? null : <Overrides task={task} workflow={workflow.data} onSaved={() => changed(null)} />}
        </>
      }
    >
      <Steps task={task} workflow={workflow} checks={checks?.data} />
      <Filed task={task} checks={checks?.data} onChanged={changed} />
      <Plan task={task} />
      <RestsOn task={task} onChanged={changed} />
    </WithDetails>
  );
}
