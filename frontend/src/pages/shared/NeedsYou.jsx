import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { GATE_RESOLUTIONS, resolveGate } from "../../api/gates";
import { listNeedsYou, NEEDS_YOU_KINDS } from "../../api/needsYou";
import { SPRINT_STATUSES, transitionSprint } from "../../api/sprints";
import { unblockSprint as liftSprintBlock } from "../../api/holds";
import { approveTask, unblockTask } from "../../api/tasks";
import { useDelayedFlag } from "../../api/useResource";
import { usePagedList } from "../../api/usePagedList";
import { paths } from "../../app/paths";
import { Link, useNavigate } from "../../app/router";
import { Button } from "../../ui/Button";
import { Caret } from "../../ui/Caret";
import { Figures } from "../../ui/Figures";
import { Mono } from "../../ui/Mono";
import { Section } from "../../ui/Section";
import { CellLine, Table } from "../../ui/Table";
import { humanize, plural, shortSha } from "../../ui/format";
import { useNotice } from "../../ui/Toast";
import { decisionSentence } from "./decisionWords";
import { shownCommit } from "./gateVersion";
import { describeTaskCounts } from "./words";

// Design README: Needs you shows at most 5, with a way to see the rest.
export const NEEDS_YOU_CAP = 5;
// The most the API returns in one page.
const MAX_PAGE = 200;

const KIND_WORDS = {
  [NEEDS_YOU_KINDS.acceptFiledWork]: "Accept filed work",
  [NEEDS_YOU_KINDS.decideFindings]: "Decide findings",
  [NEEDS_YOU_KINDS.decideNotes]: "Decide notes",
  [NEEDS_YOU_KINDS.answerRequests]: "Answer requests",
  [NEEDS_YOU_KINDS.approvePlan]: "Approve plan",
  [NEEDS_YOU_KINDS.approveMerge]: "Approve merge",
  [NEEDS_YOU_KINDS.answerQuestion]: "Answer question",
  [NEEDS_YOU_KINDS.unblock]: "Blocked",
  [NEEDS_YOU_KINDS.settleOrder]: "Settle sprint order",
  [NEEDS_YOU_KINDS.finishSprint]: "Finish sprint",
  [NEEDS_YOU_KINDS.unblockSprint]: "Blocked sprint",
};

const SPRINT_KINDS = new Set([NEEDS_YOU_KINDS.finishSprint, NEEDS_YOU_KINDS.unblockSprint]);

const itemId = (item) =>
  item.gate?.id ?? item.task_id ?? (SPRINT_KINDS.has(item.kind) ? `${item.kind}:${item.sprint_id}` : `${item.kind}:${item.project_id}`);
const itemName = (item) => item.task_key || item.task_title || "the sprint order";

// A result that passed is said in words, in the text's colour; anything else in
// the colour of what is wrong.
const TESTS_PARTS = {
  passed: { tone: "passed", text: "tests passed" },
  failed: { tone: "failed", text: "tests failed" },
  stale: { tone: "attention", text: "tests stale" },
  uncommitted: { tone: "attention", text: "tests not of the commit" },
  not_run: { tone: "attention", text: "tests not run" },
};
const GOOD_REVIEWS = new Set(["approve", "approved", "pass", "passed"]);

/** The commit a merge row shows, and so the one its Approve names. */
const rowCommit = (item) => shownCommit(item.evidence?.head_sha, item.gate_version);

/** The facts a person weighs at the merge gate (ADR-0018), as words. */
function MergeFacts({ evidence, commit }) {
  const facts = [];
  if (!evidence) facts.push({ key: "none", text: "nothing checked yet" });
  if (TESTS_PARTS[evidence?.tests_status]) facts.push({ key: "tests", ...TESTS_PARTS[evidence.tests_status] });
  if (evidence?.review_outcome) {
    facts.push(
      GOOD_REVIEWS.has(evidence.review_outcome)
        ? { key: "review", tone: "passed", text: "review approved" }
        : { key: "review", tone: "attention", text: `review ${humanize(evidence.review_outcome).toLowerCase()}` },
    );
  }
  const sha = shortSha(commit);
  if (sha) facts.push({ key: "commit", text: <Mono>{sha}</Mono> });
  return facts.map((fact, index) => (
    <React.Fragment key={fact.key}>
      {index > 0 ? ", " : ""}
      <span className={fact.tone ? `checks__${fact.tone}` : undefined}>{fact.text}</span>
    </React.Fragment>
  ));
}

const atStep = (step) => (step ? `at ${humanize(step)}` : "");

/** What a row says at its right, in few words: how far, how many, where it stopped. */
function Facts({ item }) {
  switch (item.kind) {
    case NEEDS_YOU_KINDS.approveMerge:
      return <MergeFacts evidence={item.evidence} commit={rowCommit(item)} />;
    case NEEDS_YOU_KINDS.answerQuestion: {
      const { question } = item;
      if (!question) return null;
      const recommended = question.recommendation?.option;
      return [`${question.options.length} options`, recommended ? `recommends ${recommended}` : "", atStep(question.step)]
        .filter(Boolean)
        .join(", ");
    }
    case NEEDS_YOU_KINDS.unblock:
    case NEEDS_YOU_KINDS.unblockSprint:
      return atStep(item.blocked?.step);
    case NEEDS_YOU_KINDS.answerRequests:
      return "in the backlog";
    case NEEDS_YOU_KINDS.decideFindings:
      return "S1 and S2";
    case NEEDS_YOU_KINDS.decideNotes:
      return "reported by agents";
    case NEEDS_YOU_KINDS.finishSprint:
      return describeTaskCounts(item.task_counts ?? {});
    default:
      // Where the task is: a title of any length, cut at the column's end.
      return item.gate || !item.sprint_title ? null : (
        <CellLine>
          <span className="cell-line__text" title={item.sprint_title}>
            {item.sprint_title}
          </span>
        </CellLine>
      );
  }
}

/** The order a manager proposes for the sprints, and why. */
function orderProposal(gate) {
  const order = gate.suggested_order.map((entry) => entry.title || entry.sprint_id).join(" → ");
  const reason = gate.suggested_reason ? ` ${gate.suggested_reason}` : "";
  return `${order ? `Proposed: ${order}.` : "No order proposed."}${reason}`;
}

/** What the row's decision rests on, in a line of its own: why it is blocked, what is asked, the order proposed. */
function Why({ item }) {
  if (item.gate) {
    const proposal = orderProposal(item.gate);
    return <CellLine className="needs-you__why"><span className="cell-line__text" title={proposal}>{proposal}</span></CellLine>;
  }
  if (item.kind === NEEDS_YOU_KINDS.unblock || item.kind === NEEDS_YOU_KINDS.unblockSprint) {
    const reason = item.blocked?.reason || "No reason recorded";
    return <CellLine className="needs-you__why"><span className="cell-line__text" title={reason}>{reason}</span></CellLine>;
  }
  if (item.kind === NEEDS_YOU_KINDS.answerQuestion && item.question) {
    // A question is read to be answered: up to three lines of it.
    return <span className="needs-you__why needs-you__asked" title={item.question.question}>{item.question.question}</span>;
  }
  return null;
}

/** What the row is about, and where that is: `{ href, words, name }`; `name` is what its Review button reviews. */
function aboutOf(item) {
  switch (item.kind) {
    case NEEDS_YOU_KINDS.answerRequests: {
      const requests = plural(item.count ?? 0, "request");
      return { href: paths.projectBacklog(item.project_id), words: `${requests} from agents and other systems`, name: requests };
    }
    case NEEDS_YOU_KINDS.decideFindings: {
      const findings = plural(item.count ?? 0, "finding");
      return {
        href: paths.projectFindings(item.project_id, { state: "open,open_again", severity: "S1,S2" }),
        words: `${findings} to decide`,
        name: findings,
      };
    }
    case NEEDS_YOU_KINDS.decideNotes: {
      const notes = plural(item.count ?? 0, "note");
      return { href: paths.projectNotes(item.project_id), words: `${notes} to decide`, name: notes };
    }
    default:
      if (SPRINT_KINDS.has(item.kind)) return { href: paths.sprint(item.sprint_id), words: item.sprint_title, name: "the sprint" };
      if (item.gate) return { href: paths.sprint(item.sprint_id), words: item.gate.conflict_description, name: "the order" };
      return { href: paths.task(item.task_id), words: item.task_title, name: itemName(item) };
  }
}

function What({ item }) {
  const { href, words } = aboutOf(item);
  return (
    <div className="cell-stack">
      <CellLine>
        {item.task_key ? <Figures quiet>{item.task_key}</Figures> : null}
        <Link className="row-link" href={href} title={words}>
          {words}
        </Link>
      </CellLine>
      <Why item={item} />
    </div>
  );
}

/**
 * Needs you: what waits for a person, the first row's button the primary one. Without `projectId` it spans every
 * project and names each item's project.
 *
 * A row carries the main button of its task's decision when the row can show
 * what that decision weighs (ADR-0030): a merge shows its tests, review and
 * commit and has Approve; a blocked task shows why it is blocked and where
 * it stopped and has Unblock; a proposed sprint order shows the order and
 * has Accept and Reject. A plan has to be read, and requests are several, so
 * those rows have Review, which leads to where they are decided.
 *
 * `onChanged` runs after a decision, for whatever else on the page counts
 * what waits.
 */
export function NeedsYou({ projectId = null, empty, onChanged }) {
  const client = useApiClient();
  const navigate = useNavigate();
  const list = usePagedList(
    ["needs-you", projectId],
    (apiClient, options) => listNeedsYou(apiClient, { projectId, ...options }),
    { pageSize: NEEDS_YOU_CAP },
  );
  const placeholder = useDelayedFlag(list.loading && !list.items);
  const [expanded, setExpanded] = useState(false);
  const [approvingId, setApprovingId] = useState(null);
  const [approvingAction, setApprovingAction] = useState(null);
  const [notice, setNotice] = useNotice();

  async function decide(item, settle, action = null) {
    setApprovingId(itemId(item));
    setApprovingAction(action);
    setNotice(null);
    try {
      const result = await settle();
      setNotice({ error: false, text: result.text });
      list.reload();
      onChanged?.();
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setApprovingId(null);
      setApprovingAction(null);
    }
  }

  const approve = (item) =>
    decide(item, async () => {
      // The approval names the commit the row shows: refused if the branch moved since.
      const version = rowCommit(item);
      const result = await approveTask(client, item.task_id, version ? { version } : undefined);
      return { text: decisionSentence(itemName(item), result) };
    });

  const unblock = (item) =>
    decide(item, async () => {
      await unblockTask(client, item.task_id, null);
      return { text: `Unblocked ${itemName(item)}. It is back in the queue.` };
    });

  const settleOrder = (item, resolution) =>
    decide(
      item,
      async () => {
        await resolveGate(client, item.gate.id, resolution);
        return {
          text:
            resolution === GATE_RESOLUTIONS.accept
              ? "Sprint order accepted. The sprints now run in the proposed order."
              : "Sprint order rejected. The sprints keep their order.",
        };
      },
      resolution,
    );

  const unblockSprint = (item) =>
    decide(item, async () => {
      await liftSprintBlock(client, item.sprint_id);
      return { text: `Unblocked ${item.sprint_title || "the sprint"}.` };
    });

  // Finishing tags the repository as the sprint page's Finish sprint does
  // (ADR-0036); the sprint page says the tag.
  const finishSprint = (item) =>
    decide(item, async () => {
      await transitionSprint(client, item.sprint_id, SPRINT_STATUSES.completed);
      return { text: `Finished ${item.sprint_title || "the sprint"}.` };
    });

  function showAll() {
    const missing = (list.total ?? 0) - (list.items?.length ?? 0);
    if (missing > 0) list.loadMore(Math.min(missing, MAX_PAGE));
    setExpanded(true);
  }

  const items = list.items;
  const total = list.total;
  const visible = items ? (expanded ? items : items.slice(0, NEEDS_YOU_CAP)) : [];

  // One primary button in the list: the first row's.
  const first = visible[0];

  const columns = [
    projectId
      ? null
      : {
          key: "project",
          header: "Project",
          className: "needs-you__project",
          render: (item) => (
            <CellLine cutOnPhone>
              <span className="cell-line__text" title={item.project_name}>
                {item.project_name}
              </span>
            </CellLine>
          ),
        },
    { key: "kind", header: "Kind", className: "needs-you__kind", render: (item) => KIND_WORDS[item.kind] ?? humanize(item.kind) },
    { key: "what", header: "What", className: "needs-you__what", fill: true, render: (item) => <What item={item} /> },
    {
      key: "facts",
      header: "Facts",
      numeric: true,
      className: "needs-you__facts",
      render: (item) => (
        <div className="needs-you__facts-text">
          <Facts item={item} />
        </div>
      ),
    },
    {
      key: "action",
      header: "Action",
      atEnd: true,
      className: "needs-you__action",
      render: (item) => {
        if (item.gate) {
          const busy = approvingId === item.gate.id;
          return (
            <span className="needs-you__decide">
              <Button
                variant={item === first ? "primary" : "ordinary"}
                small
                disabled={approvingId !== null}
                aria-label="Accept the proposed sprint order"
                onClick={() => settleOrder(item, GATE_RESOLUTIONS.accept)}
              >
                {busy && approvingAction === GATE_RESOLUTIONS.accept ? "Saving…" : "Accept"}
              </Button>
              <Button
                variant="ghost"
                small
                disabled={approvingId !== null}
                aria-label="Reject the proposed sprint order"
                onClick={() => settleOrder(item, GATE_RESOLUTIONS.reject)}
              >
                {busy && approvingAction === GATE_RESOLUTIONS.reject ? "Rejecting…" : "Reject"}
              </Button>
            </span>
          );
        }
        if (item.kind === NEEDS_YOU_KINDS.approveMerge) {
          return (
            <Button
              variant={item === first ? "primary" : "ordinary"}
              small
              disabled={approvingId !== null}
              aria-label={`Approve ${itemName(item)}`}
              onClick={() => approve(item)}
            >
              {approvingId === item.task_id ? "Approving…" : "Approve"}
            </Button>
          );
        }
        if (item.kind === NEEDS_YOU_KINDS.answerQuestion) {
          // The options and a field for words are on the task page, first thing on it.
          return (
            <Button
              variant={item === first ? "primary" : "ordinary"}
              small
              aria-label={`Answer ${itemName(item)}`}
              onClick={() => navigate(paths.task(item.task_id))}
            >
              Answer
            </Button>
          );
        }
        if (item.kind === NEEDS_YOU_KINDS.finishSprint) {
          return (
            <Button
              variant={item === first ? "primary" : "ordinary"}
              small
              disabled={approvingId !== null}
              aria-label={`Finish ${item.sprint_title || "the sprint"}`}
              onClick={() => finishSprint(item)}
            >
              {approvingId === itemId(item) ? "Finishing…" : "Finish"}
            </Button>
          );
        }
        if (item.kind === NEEDS_YOU_KINDS.unblockSprint) {
          return (
            <Button
              variant={item === first ? "primary" : "ordinary"}
              small
              disabled={approvingId !== null}
              aria-label={`Unblock ${item.sprint_title || "the sprint"}`}
              onClick={() => unblockSprint(item)}
            >
              {approvingId === itemId(item) ? "Unblocking…" : "Unblock"}
            </Button>
          );
        }
        if (item.kind === NEEDS_YOU_KINDS.unblock) {
          return (
            <Button
              variant={item === first ? "primary" : "ordinary"}
              small
              disabled={approvingId !== null}
              aria-label={`Unblock ${itemName(item)}`}
              onClick={() => unblock(item)}
            >
              {approvingId === item.task_id ? "Unblocking…" : "Unblock"}
            </Button>
          );
        }
        // Decided where it is read: the button leads there, as the title does.
        const { href, name } = aboutOf(item);
        return (
          <Button variant={item === first ? "primary" : "ordinary"} small aria-label={`Review ${name}`} onClick={() => navigate(href)}>
            Review
          </Button>
        );
      },
    },
  ].filter(Boolean);

  const headingId = projectId ? `needs-you-${projectId}` : "needs-you-title";
  return (
    <Section className="needs-you" id={headingId} title="Needs you" count={total} attention>
      {notice ? (
        <p className="notice notice--error" role="alert">
          {notice.text}
        </p>
      ) : null}
      {list.error ? (
        <p className="notice notice--error" role="alert">
          {list.error}
        </p>
      ) : null}
      {placeholder ? <Table caption="Needs you" columns={columns} phoneRows={false} hideHeader placeholderRows={3} /> : null}
      {items && items.length === 0 ? <p className="empty">{empty}</p> : null}
      {items && items.length > 0 ? (
        <Table caption="Needs you" columns={columns} rows={visible} rowKey={itemId} phoneRows={false} hideHeader />
      ) : null}
      {items && total > NEEDS_YOU_CAP ? (
        <Button
          variant="ghost"
          className="list-more expander"
          disabled={list.loadingMore}
          onClick={() => (expanded ? setExpanded(false) : showAll())}
        >
          <Caret direction={expanded ? "up" : "down"} />
          {expanded ? "Show fewer" : `Show all ${total}`}
        </Button>
      ) : null}
    </Section>
  );
}
