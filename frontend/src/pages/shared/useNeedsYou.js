import { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { putCiAside } from "../../api/ci";
import { errorSentence } from "../../api/client";
import { acceptFindings } from "../../api/findings";
import { GATE_RESOLUTIONS, resolveGate } from "../../api/gates";
import { unblockSprint } from "../../api/holds";
import { listNeedsYou, NEEDS_YOU_KINDS as K } from "../../api/needsYou";
import { SPRINT_STATUSES, transitionSprint } from "../../api/sprints";
import { answerTask, approveTask, unblockTask } from "../../api/tasks";
import { usePagedList } from "../../api/usePagedList";
import { useNavigate } from "../../app/router";
import { useNotice } from "../../ui/Toast";
import { decisionSentence } from "./decisionWords";
import { aboutOf, itemId, itemName, rowCommit } from "./needsYouWords";

// Design README: Needs you shows at most 5, with a way to see the rest.
export const NEEDS_YOU_CAP = 5;
// The most the API returns in one page.
const MAX_PAGE = 200;

/**
 * What waits for a person, in every project, in one or in one sprint, and what may be done
 * about each where it is listed.
 *
 * An item's decision is taken here when the list can show what it weighs
 * (ADR-0030): a merge shows its tests, review and commit; a blocked task why
 * and where; a proposed order the order; a question its words and options. A
 * plan has to be read, and requests and notes are several, so those lead to
 * where they are decided.
 *
 * `actionsOf(item)` are `{ key, label, doing, name, run?, href?, asks? }`: the
 * main one first, `quiet` for the others, `run` what it does here, `href` where
 * it leads, `asks` that a reason is asked first. `onChanged` runs after a
 * decision, for whatever else on the page counts what waits.
 */
export function useNeedsYou({ projectId = null, sprintId = null, onChanged }) {
  const client = useApiClient();
  const navigate = useNavigate();
  const list = usePagedList(["needs-you", projectId, sprintId], (apiClient, options) => listNeedsYou(apiClient, { projectId, sprintId, ...options }), {
    pageSize: NEEDS_YOU_CAP,
  });
  const [expanded, setExpanded] = useState(false);
  const [pending, setPending] = useState(null);
  const [notice, setNotice] = useNotice();

  /** Say what was done, and read again what waits. */
  function done(text) {
    setNotice({ error: false, text });
    list.reload();
    onChanged?.();
  }

  async function act(item, action) {
    if (action.href) {
      navigate(action.href);
      return;
    }
    setPending(`${itemId(item)}:${action.key}`);
    setNotice(null);
    try {
      done(await action.run());
    } catch (error) {
      setNotice({ error: true, text: errorSentence(error) });
    } finally {
      setPending(null);
    }
  }

  function actionsOf(item) {
    const name = itemName(item);
    const settle = (resolution, text) => async () => {
      await resolveGate(client, item.gate.id, resolution);
      return text;
    };
    switch (item.kind) {
      case K.approveMerge:
        return [
          {
            key: "approve",
            label: "Approve",
            doing: "Approving…",
            name: `Approve ${name}`,
            run: async () => {
              // The approval names the commit the row shows: refused if the branch moved since.
              const version = rowCommit(item);
              return decisionSentence(name, await approveTask(client, item.task_id, version ? { version } : undefined));
            },
          },
        ];
      case K.answerQuestion: {
        // An answer in a person's own words is given on the task's page, first thing on it.
        const options = (item.question?.options ?? []).map((words, index) => ({
          key: `option-${index + 1}`,
          label: words,
          doing: "Recording…",
          name: `Answer ${name}: ${words}`,
          option: true,
          recommended: item.question.recommendation?.option === index + 1,
          run: async () => (await answerTask(client, item.task_id, { option: index + 1, text: "" }))?.message || `Answered ${name}.`,
        }));
        return [...options, { key: "answer", label: "Answer", name: `Answer ${name}`, href: aboutOf(item).href, quiet: options.length > 0 }];
      }
      case K.unblock:
        return [
          {
            key: "unblock",
            label: "Unblock",
            doing: "Unblocking…",
            name: `Unblock ${name}`,
            run: async () => {
              await unblockTask(client, item.task_id, null);
              return `Unblocked ${name}. It is back in the queue.`;
            },
          },
        ];
      case K.unblockSprint:
        return [
          {
            key: "unblock",
            label: "Unblock",
            doing: "Unblocking…",
            name: `Unblock ${name}`,
            run: async () => {
              await unblockSprint(client, item.sprint_id);
              return `Unblocked ${name}.`;
            },
          },
        ];
      case K.finishSprint:
        return [
          {
            key: "finish",
            label: "Finish",
            doing: "Finishing…",
            name: `Finish ${name}`,
            // Finishing tags the repository as the sprint page's Finish sprint
            // does (ADR-0036); the sprint page says the tag.
            run: async () => {
              await transitionSprint(client, item.sprint_id, SPRINT_STATUSES.completed);
              return `Finished ${name}.`;
            },
          },
        ];
      case K.ciFailed:
        return [
          {
            key: "aside",
            label: "Put aside",
            doing: "Putting aside…",
            name: `Put ${name} aside`,
            // Up to the commit the row shows: one that failed since still waits.
            run: async () => {
              await putCiAside(client, item.project_id, { commit: item.ci.commit });
              return "Put aside. The next commit CI fails on is told again.";
            },
          },
        ];
      case K.settleOrder:
        return [
          {
            key: "accept",
            label: "Accept",
            doing: "Saving…",
            name: "Accept the proposed sprint order",
            run: settle(GATE_RESOLUTIONS.accept, "Sprint order accepted. The sprints now run in the proposed order."),
          },
          {
            key: "reject",
            label: "Reject",
            doing: "Rejecting…",
            name: "Reject the proposed sprint order",
            quiet: true,
            run: settle(GATE_RESOLUTIONS.reject, "Sprint order rejected. The sprints keep their order."),
          },
        ];
      case K.decideFindings: {
        if (!item.finding) break;
        return [
          {
            key: "accept",
            label: "Accept",
            doing: "Accepting…",
            name: `Accept ${name}`,
            run: async () => {
              const result = await acceptFindings(client, item.project_id, { findings: [item.finding.id] });
              const task = result?.task?.task_key;
              return `Accepted ${name}.${task ? ` ${task} is filed to fix it.` : ""}`;
            },
          },
          { key: "decline", label: "Decline", name: `Decline ${name}`, quiet: true, asks: true },
        ];
      }
      default:
    }
    return [{ key: "review", label: "Review", name: `Review ${aboutOf(item).name}`, href: aboutOf(item).href }];
  }

  const { items, total } = list;
  return {
    list,
    items: items && (expanded ? items : items.slice(0, NEEDS_YOU_CAP)),
    total,
    notice,
    pending,
    act,
    actionsOf,
    done,
    more:
      items && total > NEEDS_YOU_CAP
        ? {
            expanded,
            toggle() {
              const missing = total - items.length;
              if (!expanded && missing > 0) list.loadMore(Math.min(missing, MAX_PAGE));
              setExpanded(!expanded);
            },
          }
        : null,
  };
}
