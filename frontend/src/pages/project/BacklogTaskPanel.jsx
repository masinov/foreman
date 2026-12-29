import React, { useEffect } from "react";

import { BACKLOG_STATES, listBacklog } from "../../api/backlog";
import { useResource } from "../../api/useResource";
import { paths } from "../../app/paths";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Figures } from "../../ui/Figures";
import { formatNear, humanize } from "../../ui/format";
import { LongText } from "../../ui/LongText";
import { InlineMarkdown, Markdown } from "../../ui/Markdown";
import { Menu, MoreMenu } from "../../ui/Menu";
import { Mono } from "../../ui/Mono";
import { DetailsGroup, DetailsList } from "../../ui/WithDetails";
import { OpenedGroup } from "../../ui/WithOpened";
import { documentsText } from "../shared/restsOn";
import { makerWords } from "../shared/words";
import { criteriaItems } from "../task/Plan";

const TEXT_LINES = 12;
const EVERY_STATE = Object.values(BACKLOG_STATES);

/** Whether an address names this task: by its key, or by its id where it has none. */
export const isNamed = (task, name) => [task.task_key, task.id].some((own) => own?.toLowerCase() === name.toLowerCase());

/** Who filed a task, in words: a person, an agent's role, or another system. */
export function filerWords(task) {
  const { source } = task;
  if (source && (source.reporter || source.system)) {
    return [source.reporter, source.system ? `via ${source.system}` : null].filter(Boolean).join(" ");
  }
  return makerWords(task.created_by) || "unknown";
}

/** The task an agent was working on when it filed this one, or null. */
export function FiledFrom({ task }) {
  const from = task.filed_from;
  if (!from) return null;
  if (!from.title) return "Filed while working on a task that no longer exists";
  return (
    <>
      Filed while working on{" "}
      <Link className="row-link" href={paths.task(from.task_id)}>
        {from.task_key || from.title}
      </Link>
    </>
  );
}

/** Where it comes from: the findings it fixes, the sprint it was moved back from, its own page in another system. */
function originRows(task) {
  const { source } = task;
  return [
    task.findings?.length
      ? {
          key: "findings",
          term: "From",
          value: task.findings.map((finding, index) => (
            <React.Fragment key={finding.id}>
              {index ? ", " : ""}
              <Link className="row-link" href={paths.projectFindings(task.project_id, { finding: finding.finding_key })} title={finding.title}>
                <Figures>{finding.finding_key}</Figures>
              </Link>
            </React.Fragment>
          )),
        }
      : null,
    task.carried_from
      ? {
          key: "carried",
          term: "Carried from",
          value: (
            <Link className="row-link" href={paths.sprint(task.carried_from.id)}>
              {task.carried_from.title}
            </Link>
          ),
        }
      : null,
    source?.url
      ? {
          key: "source",
          term: "Source",
          value: (
            <a className="row-link" href={source.url} target="_blank" rel="noreferrer">
              {source.external_ref || "Where it was filed"}
            </a>
          ),
        }
      : null,
  ];
}

/**
 * One task of the backlog, opened from the list: what is asked, what a person
 * may do with it, its criteria and its facts. `listed` is its row; one that the
 * list does not show (another page of it, another filter, declined) is asked
 * for. `may` holds what each action does; `sprints(tasks)` are the menu's items
 * that plan it.
 */
export function BacklogTaskPanel({ projectId, taskKey, listed, ready, revision, may, onClose }) {
  const asked = useResource(
    ["backlog-task", projectId, taskKey],
    (client, options) =>
      listBacklog(client, projectId, { q: taskKey, statuses: EVERY_STATE, ...options }).then(({ items }) => ({
        task: items.find((item) => isNamed(item, taskKey)) ?? null,
      })),
    { enabled: ready && !listed },
  );
  const reload = asked.reload;
  useEffect(() => {
    if (revision) reload();
  }, [revision, reload]);
  const found = listed ?? asked.data?.task;
  if (!found) {
    return (
      <OpenedGroup title={taskKey} onClose={onClose}>
        {asked.error ? (
          <p className="notice notice--error" role="alert">
            {asked.error}
          </p>
        ) : null}
        {asked.data ? (
          <p className="empty">
            It is not in the backlog.{" "}
            <Link className="row-link" href={paths.key(taskKey)}>
              Open {taskKey}
            </Link>
          </p>
        ) : null}
      </OpenedGroup>
    );
  }
  const task = { ...found, project_id: projectId };
  const criteria = criteriaItems(task.acceptance_criteria);
  const name = task.task_key || task.title;
  const declined = task.state === BACKLOG_STATES.declined;
  return (
    <>
      <OpenedGroup title={task.task_key || "Task"} onClose={onClose}>
        <p className="opened__title">{task.title}</p>
        {task.description ? (
          <LongText className="opened__text" lines={TEXT_LINES}>
            <Markdown text={task.description} />
          </LongText>
        ) : null}
        <div className="opened__buttons">
          {may.accepts(task) ? (
            <Button variant="primary" disabled={may.busy} aria-label={`Accept ${name}`} onClick={() => may.accept(task)}>
              Accept
            </Button>
          ) : null}
          {declined ? null : (
            <Menu
              label={`Plan ${name} into`}
              trigger="Plan"
              triggerLabel={`Plan ${name}`}
              triggerClassName={may.accepts(task) ? "menu__trigger--button" : "menu__trigger--button menu__trigger--primary"}
              disabled={may.busy}
              items={may.sprints([task])}
            />
          )}
          <Button variant="ghost" disabled={may.busy} aria-label={`Edit ${name}`} onClick={() => may.edit(task)}>
            Edit
          </Button>
          <MoreMenu
            ghost
            label={`Actions for ${name}`}
            triggerLabel={`Actions for ${name}`}
            disabled={may.busy}
            items={[
              { key: "open", icon: "chevron-right", label: "Open task", href: paths.task(task.id) },
              declined
                ? null
                : { key: "decline", icon: "close", label: "Decline", danger: true, divider: true, onSelect: () => may.decline(task) },
            ].filter(Boolean)}
          />
        </div>
      </OpenedGroup>
      {criteria.length ? (
        <DetailsGroup title="Acceptance criteria" count={criteria.length}>
          <ol className="criteria">
            {criteria.map((text, index) => (
              <li key={index} className="criteria__item">
                <span className="criteria__mark" aria-hidden="true">
                  {index + 1}
                </span>
                <span className="criteria__words">
                  <InlineMarkdown text={text} />
                </span>
              </li>
            ))}
          </ol>
        </DetailsGroup>
      ) : null}
      <DetailsGroup title="Task">
        <DetailsList
          rows={[
            declined ? { key: "state", term: "State", value: "Declined" } : null,
            { key: "type", term: "Type", value: humanize(task.task_type) },
            { key: "priority", term: "Priority", value: <Figures>{task.priority ?? 0}</Figures> },
            task.labels?.length ? { key: "labels", term: "Labels", value: task.labels.join(", ") } : null,
            ...originRows(task),
            {
              key: "by",
              term: "Filed by",
              value: (
                <>
                  {filerWords(task)}
                  {task.filed_from ? (
                    <span className="opened__under">
                      <FiledFrom task={task} />
                    </span>
                  ) : null}
                </>
              ),
            },
            task.responsible ? { key: "responsible", term: "Responsible", value: task.responsible.name || task.responsible.login } : null,
            { key: "filed", term: "Filed", value: <Figures>{formatNear(task.created_at)}</Figures> },
            task.rests_on?.length
              ? {
                  key: "rests",
                  term: "Rests on",
                  value: (
                    <ul className="task-details__list">
                      {task.rests_on.map((document) => (
                        <li key={documentsText([document])}>
                          <Mono>{documentsText([document])}</Mono>
                        </li>
                      ))}
                    </ul>
                  ),
                }
              : null,
          ]}
        />
      </DetailsGroup>
    </>
  );
}
