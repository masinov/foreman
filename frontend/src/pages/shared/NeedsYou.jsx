import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { declineFinding } from "../../api/findings";
import { NEEDS_YOU_KINDS } from "../../api/needsYou";
import { useDelayedFlag } from "../../api/useResource";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { Figures } from "../../ui/Figures";
import { InlineMarkdown } from "../../ui/Markdown";
import { Section } from "../../ui/Section";
import { CellLine, Table } from "../../ui/Table";
import { formatSince } from "../../ui/format";
import { aboutOf, allFindings, itemId, itemName, kindWords, restsOn } from "./needsYouWords";
import { ReasonDialog } from "./ReasonDialog";
import { useNeedsYou } from "./useNeedsYou";

import "../../styles/lists.css";

/** What may be done about an item, the main thing first. */
function Actions({ item, needs, onAsk, options = false }) {
  const actions = needs.actionsOf(item).filter((action) => options || !action.option);
  return actions.map((action) => {
    const doing = needs.pending === `${itemId(item)}:${action.key}`;
    return (
      <Button
        key={action.key}
        variant={action.quiet && (options || !action.href) ? "ghost" : "ordinary"}
        small
        className={action.option ? "needs-you__option" : ""}
        disabled={needs.pending !== null && !action.href}
        aria-label={action.option ? undefined : action.name}
        onClick={() => (action.asks ? onAsk(item) : needs.act(item, action))}
      >
        {doing ? action.doing : action.label}
        {action.recommended && !doing ? <span className="quiet"> Recommended</span> : null}
      </Button>
    );
  });
}

/** The other findings that wait, where the item is the first of several. */
function OtherFindings({ item }) {
  if (item.kind !== NEEDS_YOU_KINDS.decideFindings || !item.finding || item.count < 2) return null;
  return (
    <Link className="needs-you__others" href={allFindings(item)}>
      All {item.count} findings
    </Link>
  );
}

/** Why a finding is not a defect, which its reporter is told. */
function DeclineDialog({ item, onClose, onDeclined }) {
  const client = useApiClient();
  const name = item ? itemName(item) : "finding";
  return (
    <ReasonDialog
      open={Boolean(item)}
      title={`Decline ${name}`}
      effect={item ? `“${item.finding.title}” is marked declined.` : ""}
      ask="Why it is declined"
      required
      confirm="Decline finding"
      doing="Declining…"
      run={(reason) => declineFinding(client, item.project_id, item.finding.id, { reason })}
      onClose={onClose}
      onDone={() => {
        onClose();
        onDeclined(`Declined ${name}.`);
      }}
    />
  );
}

/** What both lists have around their rows: the band, what went wrong, and the way to the rest. */
function NeedsYouSection({ id, needs, empty, children }) {
  const { list, notice, more, total } = needs;
  const [declining, setDeclining] = useState(null);
  return (
    <Section className="needs-you" id={id} title="Needs you" count={total || undefined} attention>
      {[notice?.text, list.error].filter(Boolean).map((words) => (
        <p key={words} className="notice notice--error" role="alert">
          {words}
        </p>
      ))}
      {list.items?.length === 0 ? <p className="empty">{empty}</p> : null}
      {children(setDeclining)}
      {more ? (
        <Button variant="ghost" className="list-more expander" disabled={list.loadingMore} onClick={more.toggle}>
          <Caret direction={more.expanded ? "up" : "down"} />
          {more.expanded ? "Show fewer" : `Show all ${total}`}
        </Button>
      ) : null}
      <DeclineDialog item={declining} onClose={() => setDeclining(null)} onDeclined={needs.done} />
    </Section>
  );
}

const NeedsKind = ({ item }) => <span className="needs-you__kind">{kindWords(item)}</span>;

/** What waits and, under it, what its decision rests on. */
function What({ item }) {
  const { key, href, words } = aboutOf(item);
  const under = restsOn(item);
  return (
    <div className="cell-stack">
      <CellLine>
        {key ? <Figures quiet>{key}</Figures> : null}
        <Link className="row-link" href={href} title={words}>
          {item.question ? words.replaceAll("`", "") : words}
        </Link>
      </CellLine>
      {under || item.count > 1 ? (
        <CellLine className="cell-under">
          {under ? (
            <span className="cell-line__text" title={under.title}>
              {under.words}
            </span>
          ) : null}
          <OtherFindings item={item} />
        </CellLine>
      ) : null}
    </div>
  );
}

/** What waits for a person in every project, as a list (docs/design/look/10-workspace.html). */
export function NeedsYou({ empty, onChanged }) {
  const needs = useNeedsYou({ onChanged });
  const placeholder = useDelayedFlag(needs.list.loading && !needs.items);
  const columns = (onAsk) => [
    {
      key: "project",
      header: "Project",
      track: "max-content",
      className: "needs-you__project",
      render: (item) => item.project_name,
    },
    { key: "kind", header: "Kind", track: "max-content", render: (item) => <NeedsKind item={item} /> },
    { key: "what", header: "What", fill: true, className: "needs-you__what", render: (item) => <What item={item} /> },
    { key: "since", header: "Waiting", numeric: true, className: "needs-you__since", render: (item) => <Figures quiet>{formatSince(item.since)}</Figures> },
    {
      key: "action",
      header: "Action",
      atEnd: true,
      className: "needs-you__action",
      render: (item) => (
        <span className="needs-you__decide">
          <Actions item={item} needs={needs} onAsk={onAsk} />
        </span>
      ),
    },
  ];
  return (
    <NeedsYouSection id="needs-you-title" needs={needs} empty={empty}>
      {(onAsk) => (
        <>
          {placeholder ? <Table caption="Needs you" columns={columns(onAsk)} phoneRows={false} hideHeader placeholderRows={3} /> : null}
          {needs.items?.length ? (
            <Table caption="Needs you" columns={columns(onAsk)} rows={needs.items} rowKey={itemId} phoneRows={false} hideHeader className="needs-you__table" />
          ) : null}
        </>
      )}
    </NeedsYouSection>
  );
}

/**
 * The same of one project or, with `sprintId`, of one sprint, each with its
 * answers in place (docs/design/look/01-project.html, 02-sprint.html). With no
 * `empty` sentence it is not there while nothing waits.
 */
export function ProjectNeedsYou({ projectId, sprintId = null, empty = "", onChanged }) {
  const needs = useNeedsYou({ projectId, sprintId, onChanged });
  if (!empty && !needs.items?.length && !needs.notice && !needs.list.error) return null;
  return (
    <NeedsYouSection id={`needs-you-${sprintId ?? projectId}`} needs={needs} empty={empty}>
      {(onAsk) =>
        needs.items?.length ? (
          <ul className="needs-cards">
            {needs.items.map((item) => {
              const { key, href, words } = aboutOf(item);
              const asked = item.kind === NEEDS_YOU_KINDS.answerQuestion;
              // The task a question is about is in the list of those under way.
              const under = asked ? null : restsOn(item);
              return (
                <li key={itemId(item)} className="needs-cards__card">
                  <div className="needs-cards__head">
                    {key ? <Figures quiet>{key}</Figures> : null}
                    <NeedsKind item={item} />
                    <Figures quiet className="needs-cards__since">
                      {formatSince(item.since)}
                    </Figures>
                  </div>
                  {asked ? (
                    <p className="needs-cards__what">
                      <InlineMarkdown text={words} />
                    </p>
                  ) : (
                    <Link className="row-link needs-cards__what" href={href}>
                      {words}
                    </Link>
                  )}
                  {under ? <p className="cell-under needs-cards__under">{under.words}</p> : null}
                  <div className="needs-cards__actions">
                    <Actions item={item} needs={needs} onAsk={onAsk} options />
                    <OtherFindings item={item} />
                  </div>
                </li>
              );
            })}
          </ul>
        ) : null
      }
    </NeedsYouSection>
  );
}
