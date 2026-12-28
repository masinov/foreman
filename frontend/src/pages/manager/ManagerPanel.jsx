import React, { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import { Button } from "../../ui/Button";
import { Field } from "../../ui/Field";
import { wrapTab } from "../../ui/focus";
import { dayHeading, dayOf, formatTime, plural } from "../../ui/format";
import { Markdown } from "../../ui/Markdown";
import { MoreMenu } from "../../ui/Menu";
import { PanelHead } from "../shared/PanelHead";
import { ReasonDialog } from "../shared/ReasonDialog";
import { useDataRefresh } from "../../api/ApiProvider";
import { useOverlay } from "../../app/frame";
import { onManagerRequest, takeManagerRequest } from "../../app/managerRequests";
import { ProposalCard } from "./ProposalCard";
import { useConversation } from "./useConversation";

import "../../styles/manager.css";

/** How near the end of the thread still counts as at the end, in CSS pixels of scroll. */
const FOLLOW_SLACK = 24;

/** "Bash, Bash, Read" as "Bash ×2, Read". */
function toolSummary(tools) {
  const counts = new Map();
  for (const name of tools) counts.set(name, (counts.get(name) || 0) + 1);
  return [...counts].map(([name, count]) => (count > 1 ? `${name} ×${count}` : name)).join(", ");
}

function Turn({ turn, onRetry, canRetry }) {
  const mine = turn.role === "user";
  return (
    <div className={`manager__turn manager__turn--${turn.role}`}>
      {/* The weight of the words says it to the eye. */}
      <span className="visually-hidden">{mine ? "You" : "Manager"}</span>
      <time className="manager__at" dateTime={turn.at ?? undefined}>
        {formatTime(turn.at)}
      </time>
      <div className="manager__said">
        {turn.text || turn.state === "streaming" ? (
          // Your words and a reply still arriving stay as written (half-written
          // Markdown would reflow as it grows); a finished reply is formatted.
          mine || turn.state === "streaming" ? (
            <p className="manager__text">
              {turn.text}
              {turn.state === "streaming" ? <span className="manager__cursor" aria-hidden="true" /> : null}
            </p>
          ) : (
            <Markdown text={turn.text} className="manager__text manager__text--formatted" />
          )
        ) : null}
        {turn.tools.length > 0 ? <p className="manager__tools">Ran {toolSummary(turn.tools)}.</p> : null}
        {(turn.proposals || []).map((proposalId) => (
          <ProposalCard key={`${proposalId}:${turn.settled || 0}`} proposalId={proposalId} />
        ))}
        {turn.state === "interrupted" ? <p className="manager__tools">This reply was cut short.</p> : null}
        {turn.state === "failed" ? (
          <p className="manager__failure" role="alert">
            <span>{turn.error}</span>
            {canRetry ? (
              <Button variant="ghost" small onClick={onRetry}>
                Retry
              </Button>
            ) : null}
          </p>
        ) : null}
      </div>
    </div>
  );
}

/**
 * The manager side bar: one conversation per project. What you write is shown as written, and so is a reply still arriving; a
 * finished reply is formatted (Markdown). It cannot change anything itself (ADR-0022): a
 * change it wants is a proposal, shown as a card the person confirms or not.
 *
 * At narrow widths the bar covers the page: focus moves into it, Tab stays
 * inside it, Escape closes it and focus goes back where it was.
 */
export function ManagerPanel({ projectId, projectName, page, context, onClose }) {
  const headingId = useId();
  const root = useRef(null);
  const overlay = useOverlay();
  const { refresh } = useDataRefresh();
  const conversation = useConversation(projectId, context, { onSettled: refresh });
  const { turns, streaming } = conversation;

  // A page asked for a plan: take the request now, or when it is made.
  const planRef = useRef(conversation.plan);
  planRef.current = conversation.plan;
  useEffect(() => {
    const take = () => {
      const request = takeManagerRequest(projectId);
      if (request) planRef.current(request);
    };
    take();
    return onManagerRequest(take);
  }, [projectId]);
  const [draft, setDraft] = useState("");
  const [asking, setAsking] = useState(false);
  const thread = useRef(null);

  // Follow the end of the conversation while the person is at the end of
  // it: a new turn, a reply as it grows, and a proposal card that loads after
  // the reply it belongs to. Scrolling up to read stops the following.
  const following = useRef(true);
  const restoreScroll = useRef(null);
  useLayoutEffect(() => {
    const saved = restoreScroll.current;
    const node = thread.current;
    if (!saved || !node) return;
    node.scrollTop = saved.scrollTop + (node.scrollHeight - saved.scrollHeight);
    restoreScroll.current = null;
  }, [turns]);
  useEffect(() => {
    const node = thread.current;
    if (node && following.current) node.scrollTop = node.scrollHeight;
  }, [turns]);
  useEffect(() => {
    const node = thread.current;
    if (!node || typeof MutationObserver !== "function") return undefined;
    const observer = new MutationObserver(() => {
      if (following.current) node.scrollTop = node.scrollHeight;
    });
    observer.observe(node, { childList: true, subtree: true, characterData: true });
    return () => observer.disconnect();
  }, []);

  function loadOlder() {
    const node = thread.current;
    if (node) {
      following.current = false;
      restoreScroll.current = { scrollHeight: node.scrollHeight, scrollTop: node.scrollTop };
    }
    conversation.loadOlder();
  }

  function onThreadScroll() {
    const node = thread.current;
    if (node) following.current = node.scrollHeight - node.scrollTop - node.clientHeight <= FOLLOW_SLACK;
  }

  function submit(event) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || streaming || !projectId) return;
    setDraft("");
    conversation.send(text);
  }

  function onKeyDown(event) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent?.isComposing) submit(event);
  }

  useEffect(() => {
    if (!overlay) return undefined;
    const previous = document.activeElement;
    const target =
      root.current?.querySelector(".manager__composer textarea:not([disabled])") || root.current?.querySelector(".manager__close");
    target?.focus();
    return () => {
      if (previous && typeof previous.focus === "function" && document.contains(previous)) previous.focus();
    };
  }, [overlay]);

  function onPanelKeyDown(event) {
    // Keys from a dialog opened over the bar reach here through its portal;
    // the dialog keeps its own focus.
    if (!overlay || !root.current?.contains(event.target)) return;
    if (event.key === "Escape") {
      // A dialog inside the bar handles its own Escape first.
      if (event.defaultPrevented) return;
      event.preventDefault();
      onClose();
      return;
    }
    wrapTab(event, root.current);
  }

  return (
    <section
      className="manager"
      aria-labelledby={headingId}
      aria-modal={overlay ? "true" : undefined}
      role={overlay ? "dialog" : undefined}
      ref={root}
      onKeyDown={onPanelKeyDown}
    >
      <PanelHead
        title="Manager"
        titleId={headingId}
        about={projectName}
        onClose={onClose}
        menu={
          <MoreMenu
            ghost
            label="Conversation"
            disabled={streaming || turns.length === 0}
            items={[{ key: "new", label: "Start a new conversation", danger: true, onSelect: () => setAsking(true) }]}
          />
        }
      />

      <div className="manager__thread" role="log" aria-live={streaming ? "off" : "polite"} aria-busy={streaming} ref={thread} onScroll={onThreadScroll}>
        {conversation.hasMore ? (
          <div className="manager__older">
            <Button variant="ghost" small onClick={loadOlder} disabled={conversation.loadingOlder}>
              {conversation.loadingOlder ? "Loading earlier messages" : "Earlier messages"}
            </Button>
            {conversation.olderError ? <span className="manager__error">{conversation.olderError}</span> : null}
          </div>
        ) : null}
        {conversation.loadError ? (
          <p className="manager__failure" role="alert">
            <span>{conversation.loadError}</span>
            <Button variant="ghost" small onClick={conversation.reloadHistory}>
              Retry
            </Button>
          </p>
        ) : null}
        {conversation.loading ? <p className="manager__quiet">Loading the conversation.</p> : null}
        {!conversation.loading && !conversation.loadError && turns.length === 0 ? (
          <p className="manager__quiet">Ask about this project, or ask for a change.</p>
        ) : null}
        {turns.map((turn, index) => {
          const day = dayOf(turn.at);
          // The times alone would not say that a day went by.
          const newDay = day && day !== (index ? dayOf(turns[index - 1].at) : dayOf(new Date()));
          return (
            <React.Fragment key={turn.key}>
              {newDay ? <p className="manager__day">{dayHeading(turn.at)}</p> : null}
              <Turn turn={turn} canRetry={index === turns.length - 1 && !streaming} onRetry={conversation.retry} />
            </React.Fragment>
          );
        })}
      </div>

      <form className="manager__composer" onSubmit={submit}>
        <div className="composer">
          <Field
            label="Message to the manager"
            hideLabel
            multiline
            rows={2}
            placeholder="Message"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={onKeyDown}
            disabled={!projectId}
          />
          <div className="manager__actions">
            {page ? <span className="manager__where">You are on: {page}</span> : null}
            <div className="manager__send">
              {conversation.canStop ? (
                <Button variant="ghost" small onClick={conversation.stop}>
                  Stop
                </Button>
              ) : null}
              <Button type="submit" small disabled={!draft.trim() || streaming || !projectId}>
                {streaming ? "Replying" : "Send"}
              </Button>
            </div>
          </div>
        </div>
      </form>

      <ReasonDialog
        open={asking}
        title="Start a new conversation?"
        effect={`This clears the conversation with the manager for ${projectName || "this project"}: ${plural(turns.length, "message")}. The manager will not remember it.${
          conversation.waitingProposals
            ? ` ${plural(conversation.waitingProposals, "proposal")} still waiting for your answer ${conversation.waitingProposals === 1 ? "is" : "are"} declined.`
            : ""
        }`}
        danger
        confirm="Start a new conversation"
        doing="Clearing"
        run={conversation.clear}
        onClose={() => setAsking(false)}
        onDone={() => setAsking(false)}
      />
    </section>
  );
}
