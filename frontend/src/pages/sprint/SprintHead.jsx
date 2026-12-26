import React, { useState } from "react";

import { useApiClient } from "../../api/ApiProvider";
import { errorSentence } from "../../api/client";
import { blockSprint } from "../../api/holds";
import { deleteSprint, SPRINT_STATUSES, transitionSprint } from "../../api/sprints";
import { useForgetResources } from "../../api/useResource";
import { askManager, planSprintRequest } from "../../app/managerRequests";
import { paths } from "../../app/paths";
import { useNavigate } from "../../app/router";
import { Button } from "../../ui/Button";
import { MoreMenu } from "../../ui/Menu";
import { LongText } from "../../ui/LongText";
import { Mono } from "../../ui/Mono";
import { formatDay, shortSha } from "../../ui/format";
import { Spend } from "../../ui/Spend";
import { useToast } from "../../ui/Toast";
import { TitleBlock } from "../../ui/TitleBlock";
import { DetailsGroup, DetailsList } from "../../ui/WithDetails";
import { TaskCounts } from "../shared/TaskCounts";
import { ReasonDialog } from "../shared/ReasonDialog";
import { SprintHoldControls } from "../shared/SprintHoldControls";
import { UnusableDefinitions } from "../shared/UnusableDefinitions";
import { WorkStatus } from "../shared/WorkStatus";
import { EditSprintDialog } from "./EditSprintDialog";

/** A sprint in a sentence: by its title, so a toast says which one. */
const nameOf = (sprint) => sprint?.title || "the sprint";

// The one state change that applies to a sprint now.
const STATE_ACTIONS = {
  [SPRINT_STATUSES.planned]: {
    label: "Start sprint",
    doing: "Starting…",
    target: SPRINT_STATUSES.active,
    done: (sprint) => `Started ${nameOf(sprint)}.`,
  },
  [SPRINT_STATUSES.active]: {
    label: "Finish sprint",
    doing: "Finishing…",
    target: SPRINT_STATUSES.completed,
    confirm: true,
    done: (sprint) => `Finished ${nameOf(sprint)}.`,
  },
  [SPRINT_STATUSES.completed]: {
    label: "Reopen sprint",
    doing: "Reopening…",
    target: SPRINT_STATUSES.active,
    done: (sprint) => `Reopened ${nameOf(sprint)}.`,
  },
};

/**
 * What More offers, each with what will happen in words. Block and Cancel
 * exist while a sprint is planned or active; delete always.
 */
export const SPRINT_ACTIONS = {
  block: {
    label: "Block sprint",
    title: "Block this sprint",
    effect:
      "Nothing in the sprint runs until someone unblocks it: a running step finishes first. It is not finished, and the next sprint does not start. It waits in Needs you.",
    ask: "Why it is blocked",
    hint: "Shown wherever it holds work.",
    required: true,
    confirm: "Block sprint",
    doing: "Blocking…",
    done: (sprint) => `Blocked ${nameOf(sprint)}.`,
    run: (client, sprint, reason) => blockSprint(client, sprint.id, reason),
  },
  plan: {
    label: "Plan this sprint",
    title: "Plan this sprint",
    effect:
      "The manager reads the sprint's goal, the spec and the repository, and proposes the tasks that reach the goal. The proposal appears in the manager's side bar. Who confirms it is this project's \u201cApprove plans\u201d setting.",
    confirm: "Ask the manager",
    doing: "Asking…",
    done: (sprint) => `Asked the manager to plan ${nameOf(sprint)}.`,
    run: async (client, sprint) => askManager(planSprintRequest(sprint)),
  },
  cancel: {
    label: "Cancel sprint",
    title: "Cancel this sprint",
    effect:
      "The sprint is closed as cancelled and nothing in it runs again. Its tasks and their history stay. It cannot be reopened.",
    confirm: "Cancel sprint",
    doing: "Cancelling…",
    danger: true,
    done: (sprint) => `Cancelled ${nameOf(sprint)}.`,
    run: (client, sprint) => transitionSprint(client, sprint.id, SPRINT_STATUSES.cancelled),
  },
  delete: {
    label: "Delete sprint",
    title: "Delete this sprint",
    effect: "The sprint and its tasks are deleted. This cannot be undone. A sprint with a task that has run or merged is not deleted: its record stays.",
    confirm: "Delete sprint",
    doing: "Deleting…",
    danger: true,
    done: (sprint) => `Deleted ${nameOf(sprint)}.`,
    run: (client, sprint) => deleteSprint(client, sprint.id),
  },
};

export function sprintActionsFor(sprint) {
  const open = sprint.status === SPRINT_STATUSES.planned || sprint.status === SPRINT_STATUSES.active;
  if (!open) return ["delete"];
  // A blocked sprint is unblocked beside its title, not from More; a workspace-blocked
  // or ready-to-finish sprint cannot be blocked here either.
  const blocked = Boolean(sprint.block) || sprint.work?.state === "blocked";
  const ready = sprint.status === SPRINT_STATUSES.active && (sprint.ready_to_finish || sprint.work?.state === "ready_to_finish");
  const block = blocked || ready ? [] : ["block"];
  // Planning starts from the goal: a sprint without one has nothing to plan from.
  return (sprint.goal || "").trim() ? ["plan", ...block, "cancel", "delete"] : [...block, "cancel", "delete"];
}

/**
 * The state: "Ready to finish" once an active sprint's every task is done or
 * cancelled, which is on hover (ADR-0037); for a finished sprint the commit its tag marks (spec
 * 6.4, ADR-0036): "Finished 20 Nov at 6f79f4a", the tag's name on hover; or
 * "Finished 20 Nov, not tagged", the reason on hover.
 */
function StateWords({ sprint }) {
  const said = stateSentence(sprint);
  if (sprint.status === SPRINT_STATUSES.active && sprint.ready_to_finish) {
    return <span title="Every task is done or cancelled.">{said}</span>;
  }
  const checkpoint = sprint.status === SPRINT_STATUSES.completed ? sprint.checkpoint : null;
  if (!checkpoint) return said;
  if (checkpoint.problem) {
    return (
      <span title={checkpoint.problem}>
        {said}, <span className="tone-failed">not tagged</span>
      </span>
    );
  }
  return (
    <span title={`Tagged ${checkpoint.tag}`}>
      {said} at <Mono>{shortSha(checkpoint.sha)}</Mono>
    </span>
  );
}

function stateSentence(sprint) {
  const started = formatDay(sprint.started_at);
  const finished = formatDay(sprint.completed_at);
  switch (sprint.status) {
    case SPRINT_STATUSES.active:
      // Every task done or cancelled: the next move is finishing it (ADR-0037).
      if (sprint.ready_to_finish) return "Ready to finish";
      return started ? `Active since ${started}` : "Active";
    case SPRINT_STATUSES.planned:
      return "Planned, not started";
    case SPRINT_STATUSES.completed:
      return finished ? `Finished ${finished}` : "Finished";
    case "cancelled":
      return "Cancelled";
    default:
      return sprint.status;
  }
}

const isOpen = (sprint) => sprint.status === SPRINT_STATUSES.planned || sprint.status === SPRINT_STATUSES.active;

/** The sprint's facts, a group of its details column. */
export function SprintDetails({ sprint }) {
  const totals = sprint.totals ?? {};
  return (
    <DetailsGroup id="sprint-details" title="Details" hideTitle>
      <DetailsList
        rows={[
          { key: "state", term: "State", value: <StateWords sprint={sprint} /> },
          // What its work is doing now (ADR-0043), the line the strip shows.
          isOpen(sprint) && sprint.work ? { key: "work", term: "Work", value: <WorkStatus work={sprint.work} /> } : null,
          { key: "tasks", term: "Tasks", value: <TaskCounts counts={sprint.task_counts} separator=", " /> },
          { key: "spend", term: "Spend", value: <Spend amount={totals.total_cost_usd} tokens={totals.total_token_count} /> },
          sprint.picks_own_tasks
            ? { key: "foreman", term: "Started by Foreman", value: `${sprint.started_by_foreman ?? 0} of ${sprint.foreman_limit ?? 0}` }
            : null,
        ]}
      />
    </DetailsGroup>
  );
}

/**
 * The title, the goal under it (its first lines, then "Show all"), and what
 * may be done: Pause, Stop or Resume, the state action that applies, and Edit
 * with the rest under More. `onChanged` runs after a save or a state change so the page reads
 * again.
 */
export function SprintHead({ sprint, onChanged }) {
  const client = useApiClient();
  const { show } = useToast();
  const forget = useForgetResources();
  const [editing, setEditing] = useState(false);
  const [finishing, setFinishing] = useState(false);
  const [pending, setPending] = useState(false);
  const [refusal, setRefusal] = useState(null);
  const action = STATE_ACTIONS[sprint.status] ?? null;
  const navigate = useNavigate();
  const [chosen, setChosen] = useState(null);
  const more = chosen ? SPRINT_ACTIONS[chosen] : null;
  const blocked = Boolean(sprint.block) || sprint.work?.state === "blocked";

  async function changeState() {
    if (action?.confirm) {
      setRefusal(null);
      setFinishing(true);
      return;
    }
    setPending(true);
    setRefusal(null);
    try {
      await transitionSprint(client, sprint.id, action.target);
      if (action?.done) show(action.done(sprint));
      onChanged();
    } catch (error) {
      setRefusal(errorSentence(error));
    } finally {
      setPending(false);
    }
  }

  const open = isOpen(sprint);
  return (
    <>
      <TitleBlock
        title={sprint.title}
        actions={
          <>
            {open ? (
              <SprintHoldControls
                sprintId={sprint.id}
                sprintTitle={sprint.title}
                work={sprint.work}
                planned={sprint.status === SPRINT_STATUSES.planned}
                showBlock={false}
                onChanged={onChanged}
              />
            ) : null}
            {action ? (
              <Button
                disabled={pending || (sprint.status === SPRINT_STATUSES.planned && blocked)}
                title={sprint.status === SPRINT_STATUSES.planned && blocked ? "Unblock before starting this sprint." : undefined}
                onClick={changeState}
              >
                {pending ? action.doing : action.label}
              </Button>
            ) : null}
            <MoreMenu
              label="Sprint actions"
              items={[
                { key: "edit", label: "Edit sprint", onSelect: () => setEditing(true) },
                ...sprintActionsFor(sprint).map((name) => ({
                  key: name,
                  label: SPRINT_ACTIONS[name].label,
                  danger: Boolean(SPRINT_ACTIONS[name].danger),
                  divider: name === "cancel" || (name === "delete" && !sprintActionsFor(sprint).includes("cancel")),
                  onSelect: () => {
                    setRefusal(null);
                    setChosen(name);
                  },
                })),
              ]}
            />
          </>
        }
      >
        <div className="sprint__goal" role="group" aria-label="Goal">
          {sprint.goal ? (
            <LongText short>{sprint.goal}</LongText>
          ) : (
            <p>No goal is written. Edit sprint, under More, adds one; the manager plans the sprint from it.</p>
          )}
        </div>
      </TitleBlock>
      <ReasonDialog
        open={finishing}
        title="Finish this sprint"
        effect={
          sprint.ready_to_finish
            ? "Closes the sprint, writes its checkpoint and sprint copies, and tags the repository."
            : "Closes the sprint, writes its checkpoint and sprint copies, and tags the repository. Unresolved tasks prevent finishing."
        }
        confirm="Finish sprint"
        doing="Finishing…"
        run={() => transitionSprint(client, sprint.id, SPRINT_STATUSES.completed)}
        onClose={() => setFinishing(false)}
        onDone={() => {
          setFinishing(false);
          show(STATE_ACTIONS[SPRINT_STATUSES.active].done(sprint));
          onChanged();
        }}
      />
      <ReasonDialog
        open={Boolean(more)}
        title={more?.title}
        effect={more?.effect}
        ask={more?.ask}
        hint={more?.hint}
        required={Boolean(more?.required)}
        danger={Boolean(more?.danger)}
        confirm={more?.confirm}
        doing={more?.doing}
        run={(text) => more.run(client, sprint, text)}
        onClose={() => setChosen(null)}
        onDone={() => {
          const name = chosen;
          const done = SPRINT_ACTIONS[name]?.done;
          setChosen(null);
          if (done) show(done(sprint));
          // A deleted sprint has no page; go to the project it was in.
          if (name === "delete") {
            forget(["sprint", sprint.id], ["sprint-tasks", sprint.id], ["sprint-queue", sprint.project_id]);
            navigate(paths.project(sprint.project_id));
          }
          else onChanged();
        }}
      />
      {sprint.status === SPRINT_STATUSES.planned && blocked ? (
        <p className="notice">Unblock before starting this sprint.</p>
      ) : null}
      {open ? <UnusableDefinitions projectId={sprint.project_id} unusable={sprint.work?.unusable} /> : null}
      {refusal ? (
        <p className="notice notice--error" role="alert">
          {refusal}
        </p>
      ) : null}
      <EditSprintDialog
        open={editing}
        sprint={sprint}
        onClose={() => setEditing(false)}
        onSaved={() => {
          setEditing(false);
          show(`Saved ${nameOf(sprint)}.`);
          onChanged();
        }}
      />
    </>
  );
}
