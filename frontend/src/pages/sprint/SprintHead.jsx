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
import { LongText } from "../../ui/LongText";
import { PageHead } from "../../ui/PageHead";
import { useToast } from "../../ui/Toast";
import { ReasonDialog } from "../shared/ReasonDialog";
import { SprintHoldControls } from "../shared/SprintHoldControls";
import { DayLimit } from "../shared/DayLimit";
import { UnusableDefinitions } from "../shared/UnusableDefinitions";
import { EditSprintDialog } from "./EditSprintDialog";
import { SprintState } from "./SprintDetails";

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
      "Nothing in the sprint runs until someone unblocks it, and the next sprint does not start. A running step finishes first.",
    ask: "Why it is blocked",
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
      "The manager proposes the tasks that reach the goal, in its side bar. Who confirms them is Plans, under Approvals in this project's settings.",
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

const isOpen = (sprint) => sprint.status === SPRINT_STATUSES.planned || sprint.status === SPRINT_STATUSES.active;

/**
 * In the top bar what its work is doing or its state, and what may be done: Pause
 * or Resume, the state action that applies, and Edit, Stop and the rest under
 * More; in the page the title, whole, over the goal (its first lines, then
 * "Show all"). `onChanged` runs after a save or a state change so the page reads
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
  // A sprint with work left cannot be finished: until then its button is an item of the menu.
  const early = sprint.status === SPRINT_STATUSES.active && !sprint.ready_to_finish;
  return (
    <>
      <PageHead
        title={sprint.title}
        titleOnPage
        state={<SprintState sprint={sprint} />}
        actions={
          <SprintHoldControls
            sprintId={open ? sprint.id : null}
            sprintTitle={sprint.title}
            work={sprint.work}
            planned={sprint.status === SPRINT_STATUSES.planned}
            showBlock={false}
            startsWorkerOf={open ? sprint.project_id : null}
            label="Sprint actions"
            more={[
              { key: "edit", label: "Edit sprint", onSelect: () => setEditing(true) },
              early ? { key: "state", label: action.label, onSelect: changeState } : null,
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
            onChanged={onChanged}
          >
            {action && !early ? (
              <Button
                disabled={pending || (sprint.status === SPRINT_STATUSES.planned && blocked)}
                title={sprint.status === SPRINT_STATUSES.planned && blocked ? "Unblock before starting this sprint." : undefined}
                onClick={changeState}
              >
                {pending ? action.doing : action.label}
              </Button>
            ) : null}
          </SprintHoldControls>
        }
      >
        <div className="sprint__goal" role="group" aria-label="Goal">
          {sprint.goal ? <LongText short>{sprint.goal}</LongText> : <p>No goal is written.</p>}
        </div>
      </PageHead>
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
      {open ? <DayLimit spent={sprint.work?.day_limit} /> : null}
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
