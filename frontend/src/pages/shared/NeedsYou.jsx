import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { declineFinding } from "../../api/findings";
import { NEEDS_YOU_KINDS } from "../../api/needsYou";
import { Link } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { Figures } from "../../ui/Figures";
import { InlineMarkdown } from "../../ui/Markdown";
import { Section } from "../../ui/Section";
import { formatSince } from "../../ui/format";
import { aboutOf, allFindings, itemId, itemName, kindWords, restsOn } from "./needsYouWords";
import { ReasonDialog } from "./ReasonDialog";
import { useNeedsYou } from "./useNeedsYou";

import "../../styles/lists.css";

/** What may be done about an item: a question's options or, with the one that is asked for last and white, the rest. */
function Actions({ item, needs, onAsk, options = false }) {
  const actions = needs.actionsOf(item).filter((action) => Boolean(action.option) === options);
  const main = options ? null : actions[0];
  return (options ? actions : actions.slice().reverse()).map((action) => {
    const doing = needs.pending === `${itemId(item)}:${action.key}`;
    return (
      <Button
        key={action.key}
        variant={options ? "ordinary" : action === main ? "primary" : "ghost"}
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
      effect={item ? item.finding.title : ""}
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

/**
 * One thing that waits: in small text whose it is, what kind and for how long,
 * then what is asked and what the decision rests on, and what may be done at its
 * right (under it on a phone).
 */
function Item({ item, needs, onAsk, everyProject }) {
  const { key, href, words, outside } = aboutOf(item);
  const asked = item.kind === NEEDS_YOU_KINDS.answerQuestion;
  const under = restsOn(item);
  const hasOptions = !everyProject && needs.actionsOf(item).some((action) => action.option);
  return (
    <li className="needs-you__item">
      <div className="needs-you__words">
        <p className="needs-you__head">
          {everyProject ? <span>{item.project_name}</span> : null}
          {key ? <Figures quiet>{key}</Figures> : null}
          <span>{kindWords(item)}</span>
          <Figures quiet>{formatSince(item.since)}</Figures>
        </p>
        {asked ? (
          // Answer leads to the question: among those of every project its first lines are enough.
          <p className={everyProject ? "needs-you__what needs-you__what--cut" : "needs-you__what"}>
            <InlineMarkdown text={words} />
          </p>
        ) : (
          <p className="needs-you__what">
            {outside ? (
              <a className="row-link" href={href} target="_blank" rel="noreferrer">
                {words}
              </a>
            ) : (
              <Link className="row-link" href={href}>
                {words}
              </Link>
            )}
          </p>
        )}
        {under ? (
          <p className="cell-under needs-you__under">
            {asked ? (
              <Link className="row-link" href={href}>
                {under.words}
              </Link>
            ) : (
              under.words
            )}
          </p>
        ) : null}
        {hasOptions ? (
          <div className="needs-you__options">
            <Actions item={item} needs={needs} onAsk={onAsk} options />
          </div>
        ) : null}
      </div>
      <div className="needs-you__actions">
        <OtherFindings item={item} />
        <Actions item={item} needs={needs} onAsk={onAsk} />
      </div>
    </li>
  );
}

/**
 * What waits for a person, the first thing on a page
 * (docs/design/look/README.md, "What waits for a person"): in one project, in one
 * of its sprints or, without either, in every project. A question's options are
 * there to be picked but among those of every project. While nothing waits
 * it is not there.
 */
export function NeedsYou({ projectId = null, sprintId = null, onChanged }) {
  const needs = useNeedsYou({ projectId, sprintId, onChanged });
  const { list, items, notice, more, total } = needs;
  const [declining, setDeclining] = useState(null);
  const wrong = [notice?.text, list.error].filter(Boolean);
  if (!items?.length && !wrong.length) return null;
  return (
    <Section needs className="needs-you" id="needs-you-title" title="Needs you" count={total || undefined} attention>
      {wrong.map((words) => (
        <p key={words} className="notice notice--error" role="alert">
          {words}
        </p>
      ))}
      {items?.length ? (
        <ul className="needs-you__list" aria-label="Needs you">
          {items.map((item) => (
            <Item key={itemId(item)} item={item} needs={needs} onAsk={setDeclining} everyProject={!projectId} />
          ))}
        </ul>
      ) : null}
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
