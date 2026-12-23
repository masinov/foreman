"""An agent's hold of a resource for one command (ADR-0051 decision 9, R3).

A step that needs a resource only in short bursts does not declare it on
the step (``needs``), which would hold it for the step's whole length. Its
agent runs ``foreman resource hold <name> -- <command>`` instead: the
resource is held while the command runs and given back when it ends.

- **In turn.** The hold is a lease of the resource, as a step's is: it is
  taken while the resource's holders, and the steps and commands of any
  project that asked for it before and still wait, are fewer than its
  number. A command that cannot take it waits (a command wait, apart from
  its step's), asking again every few seconds, up to its ``--wait-seconds``.
- **A time limit.** The hold is given back by its limit whatever happens:
  its lease never runs past it, and the command that asked ends its
  command there. A command that stops renewing it (killed) lets it lapse
  within a minute.
- **Refused, with the reason**, when the task already holds another
  resource (its step's, or another command's) and would have to wait for
  this one: two tasks could each hold what the other waits for.
- **Recorded.** The wait, the hold, a refusal and the hold's end are
  events of the step's run, on the task's Activity.

This module is what the engine (``foreman.runner.hold_broker`` in the
engine's process) and the server's worker route
(``/worker/steps/{id}/holds/...``) both call: one rule, wherever the step
runs.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..definitions.needs import StepPlans, unconfirmed_words, usable_resources
from ..domain.leases import generate_lease_token
from ..domain.models import Event, Run
from ..domain.resources import (
    COMMAND_HOLD_DEFAULT_LIMIT_SECONDS,
    COMMAND_HOLD_LEASE_SECONDS,
    COMMAND_HOLD_MAX_LIMIT_SECONDS,
    COMMAND_HOLD_RENEW_SECONDS,
    DECIDED_BY_FOREMAN,
    HOLD_KIND_COMMAND,
    MERGE_RESOURCE,
    PLACE_WORKER,
    Resource,
    ResourceError,
    clean_resource_name,
)
from ..history.records import new_id
from ..store import ForemanStore
from .limits import resolve_project_settings
from .step_resources import wait_words

#: The events a task gets, on the run of the step whose agent asked.
HOLD_WAIT_EVENT = "engine.resource_hold_wait"
HOLD_TAKEN_EVENT = "engine.resource_hold_taken"
HOLD_REFUSED_EVENT = "engine.resource_hold_refused"
HOLD_ENDED_EVENT = "engine.resource_hold_ended"
HOLD_LEFT_EVENT = "engine.resource_hold_left"

#: What an answer to an ask says.
HELD = "held"
WAITING = "waiting"
REFUSED = "refused"
#: The command runs with no hold: nobody counts the resource, or its step holds it.
UNHELD = "unheld"

#: What a command may ask (the broker's paths, and the worker route's).
ACTIONS: tuple[str, ...] = ("ask", "renew", "give-back", "leave")

#: How a hold ended, as its command says.
ENDINGS = ("done", "limit", "lost", "interrupted", "step_ended")


@dataclass(frozen=True, slots=True)
class HoldPlace:
    """Where a command's ask comes from: a task's or sprint's running step, and the machine it runs on."""

    project_id: str
    task_id: str | None = None
    #: The worker whose machine runs the step; ``None`` for the server.
    worker_id: str | None = None
    #: Who holds the lease: the engine, or the worker.
    holder_id: str = ""
    #: The sprint's workflow instance when ``task_id`` is None.
    instance_id: str | None = None


def clean_limit(value: Any) -> float:
    """A command's time limit in seconds: the default when not given, refused past the longest."""

    if value is None or value == "":
        return COMMAND_HOLD_DEFAULT_LIMIT_SECONDS
    try:
        seconds = float(value)
    except (TypeError, ValueError) as exc:
        raise ResourceError(f"The time limit must be a number of seconds, not {value!r}.") from exc
    if not seconds > 0:
        raise ResourceError("The time limit must be more than 0 seconds.")
    if seconds > COMMAND_HOLD_MAX_LIMIT_SECONDS:
        raise ResourceError(
            f"The time limit may be at most {int(COMMAND_HOLD_MAX_LIMIT_SECONDS)} seconds; a "
            "longer use of a resource is the step's: name it in the step's needs."
        )
    return seconds


class CommandHolds:
    """Takes, renews and gives back resources held for one command."""

    def __init__(self, store: ForemanStore) -> None:
        self.store = store

    # Asking --------------------------------------------------------------

    def ask(
        self,
        place: HoldPlace,
        name: str,
        *,
        limit_seconds: Any = None,
        command: str = "",
    ) -> dict[str, Any]:
        """Take the resource for a command, or say why it waits or is refused."""

        try:
            name = clean_resource_name(name)
            limit = clean_limit(limit_seconds)
        except ResourceError as exc:
            return {"state": REFUSED, "reason": str(exc)}
        run = self._running_run(place)
        if run is None:
            what = "task" if place.task_id is not None else "sprint"
            return {
                "state": REFUSED,
                "reason": f"No step of this {what} is running: a resource is held for a "
                "command of a running step only.",
            }
        found = self._resource(place, name)
        if isinstance(found, str):
            self._event(run, HOLD_REFUSED_EVENT, {"name": name, "reason": found, "command": command})
            return {"state": REFUSED, "reason": found}
        resource = found
        if resource.decided_by != DECIDED_BY_FOREMAN or resource.holders is None:
            return {
                "state": UNHELD,
                "reason": f"Nobody counts {name}'s holders: the command runs without a hold.",
            }
        if any(
            lease.resource_id == resource.id and lease.hold_kind != HOLD_KIND_COMMAND
            for lease in self.store.resource_holds(
                task_id=place.task_id, instance_id=place.instance_id
            )
        ):
            return {
                "state": UNHELD,
                "reason": f"This step holds {name} already (its needs): the command runs in that hold.",
            }
        plans = StepPlans(needs=(name,), plans=((resource.id,),), resources={resource.id: resource})
        token = generate_lease_token()
        take = self.store.take_resources(
            project_id=place.project_id,
            task_id=place.task_id,
            instance_id=place.instance_id,
            step=run.workflow_step,
            holder_id=place.holder_id,
            lease_token=token,
            needs=(name,),
            plans=plans.plans,
            lease_seconds=COMMAND_HOLD_LEASE_SECONDS,
            kind=HOLD_KIND_COMMAND,
            limit_seconds=limit,
            run_id=run.id,
        )
        if take.missing:
            reason = f"{name} is no longer in the registry."
            self._event(run, HOLD_REFUSED_EVENT, {"name": name, "reason": reason, "command": command})
            return {"state": REFUSED, "reason": reason}
        if take.refused_holding:
            holding = ", ".join(self._name_of(resource_id) for resource_id in take.refused_holding)
            reason = (
                f"Refused: this step holds {holding} and {name} is not free "
                f"({wait_words(self.store, take, plans, place.project_id)}). Waiting for one "
                "resource while holding another could make two tasks wait for each other. "
                f"Ask for {name} when this step holds nothing else, or name both in the step's needs."
            )
            self._event(
                run,
                HOLD_REFUSED_EVENT,
                {"name": name, "reason": reason, "holding": list(take.refused_holding), "command": command},
            )
            return {"state": REFUSED, "reason": reason}
        if take.ready:
            waited = round(float(take.waited.get(resource.id, 0.0)), 1)
            line = (
                f"The agent holds {name} for one command (limit {_seconds(limit)})"
                + (f", after waiting {waited}s." if take.wait is not None else ".")
            )
            self._event(
                run,
                HOLD_TAKEN_EVENT,
                {
                    "name": name,
                    "resource_id": resource.id,
                    "limit_seconds": limit,
                    "waited_seconds": waited,
                    "command": command,
                    "reason": line,
                },
            )
            return {
                "state": HELD,
                "hold_id": token,
                "name": name,
                "limit_seconds": limit,
                "renew_seconds": COMMAND_HOLD_RENEW_SECONDS,
                "waited_seconds": waited,
            }
        reason = wait_words(self.store, take, plans, place.project_id)
        if take.started_waiting:
            self._event(
                run,
                HOLD_WAIT_EVENT,
                {
                    "name": name,
                    "resource_id": resource.id,
                    "command": command,
                    "reason": f"A command waits for {name}: {reason}.",
                },
            )
        return {"state": WAITING, "reason": reason}

    def leave(self, place: HoldPlace, name: str, *, waited_seconds: Any = None) -> dict[str, Any]:
        """A command stops waiting (its ``--wait-seconds`` passed, or it was stopped)."""

        left = self.store.leave_resource_wait(
            place.task_id, instance_id=place.instance_id, kind=HOLD_KIND_COMMAND
        )
        run = self._running_run(place)
        if left and run is not None:
            seconds = _number(waited_seconds)
            self._event(
                run,
                HOLD_LEFT_EVENT,
                {
                    "name": name,
                    "waited_seconds": seconds,
                    "reason": f"A command stopped waiting for {name}"
                    + (f" after {seconds}s." if seconds is not None else "."),
                },
            )
        return {"left": left}

    # Holding ---------------------------------------------------------------

    def renew(self, place: HoldPlace, hold_id: str) -> dict[str, Any]:
        """Keep a command's hold; ``held`` false once it is given back (its limit) or lapsed."""

        renewed, left = self.store.renew_command_hold(
            task_id=place.task_id,
            instance_id=place.instance_id,
            lease_token=str(hold_id or ""),
            duration_seconds=COMMAND_HOLD_LEASE_SECONDS,
        )
        if not renewed:
            return {
                "held": False,
                "reason": "The hold has ended: its time limit passed, or it was not renewed in time.",
            }
        return {"held": True, "seconds_left": round(max(0.0, left or 0.0), 1)}

    def give_back(
        self,
        place: HoldPlace,
        hold_id: str,
        *,
        ended: str = "done",
        exit_code: Any = None,
        held_seconds: Any = None,
    ) -> dict[str, Any]:
        """Give back a command's hold, and record how it ended."""

        leases = self.store.release_command_hold(
            task_id=place.task_id, instance_id=place.instance_id, lease_token=str(hold_id or "")
        )
        if not leases:
            return {"given_back": False}
        ended = ended if ended in ENDINGS else "done"
        run = self.store.get_run(leases[0].run_id) if leases[0].run_id else None
        names = ", ".join(self._name_of(lease.resource_id) for lease in leases)
        seconds = _number(held_seconds)
        words = {
            "done": "the command ended",
            "limit": "the command outlived its time limit and was ended",
            "lost": "the hold lapsed and the command was ended",
            "interrupted": "the command was stopped",
            "step_ended": "its step ended",
        }[ended]
        if run is not None:
            self._event(
                run,
                HOLD_ENDED_EVENT,
                {
                    "name": names,
                    "ended": ended,
                    "exit_code": exit_code if isinstance(exit_code, int) else None,
                    "held_seconds": seconds,
                    "reason": f"The agent gave back {names}: {words}"
                    + (f", after {seconds}s." if seconds is not None else "."),
                },
            )
        return {"given_back": True}

    # Helpers ---------------------------------------------------------------

    def _running_run(self, place: HoldPlace) -> Run | None:
        if place.task_id is not None:
            runs = self.store.list_runs(task_id=place.task_id, status="running")
        elif place.instance_id is not None:
            runs = self.store.list_runs(instance_id=place.instance_id, status="running")
        else:
            return None
        return runs[-1] if runs else None

    def _resource(self, place: HoldPlace, name: str) -> Resource | str:
        """The resource the name means for this step, or why it cannot be held."""

        if name == MERGE_RESOURCE:
            return (
                "The project's merge is held by its merge step only; a command does not hold it."
            )
        project = self.store.get_project(place.project_id)
        if project is None:
            return f"Project {place.project_id} is not known."
        usable = usable_resources(self.store, project, resolve_project_settings(project))
        single = usable.single.get(name)
        if single is not None:
            return single
        workers = usable.of_workers.get(name, ())
        if workers:
            for resource in workers:
                if resource.place == PLACE_WORKER and resource.worker_id == place.worker_id:
                    return resource
            here = "the server" if place.worker_id is None else "another worker"
            return (
                f"{name} is a worker's resource, and this step runs on {here}: only a step "
                "that runs on that worker may hold it."
            )
        if name in usable.unconfirmed:
            return f"{name} is a resource {unconfirmed_words(project.id, name)}."
        return (
            f"{name} is neither project {project.id}'s own resource, nor a server's resource it "
            f"uses (`foreman resource use {name} --project {project.id}`), nor a resource of "
            "the worker that runs this step."
        )

    def _name_of(self, resource_id: str) -> str:
        resource = self.store.get_resource(resource_id)
        return resource.name if resource is not None else resource_id

    def _event(self, run: Run, event_type: str, payload: dict[str, Any]) -> None:
        self.store.save_event(
            Event(
                id=new_id("event"),
                run_id=run.id,
                task_id=run.task_id,
                project_id=run.project_id,
                event_type=event_type,
                role_id=run.role_id,
                payload={"step": run.workflow_step, **payload},
                instance_id=run.instance_id if run.task_id is None else None,
            )
        )


def answer_action(holds: CommandHolds, place: HoldPlace, action: str, body: dict[str, Any]) -> dict[str, Any]:
    """One action of ``foreman resource hold`` (the broker's protocol), answered for ``place``."""

    if action == "ask":
        return holds.ask(
            place,
            str(body.get("name") or ""),
            limit_seconds=body.get("limit_seconds"),
            command=str(body.get("command") or "")[:500],
        )
    if action == "renew":
        return holds.renew(place, str(body.get("hold_id") or ""))
    if action == "give-back":
        return holds.give_back(
            place,
            str(body.get("hold_id") or ""),
            ended=str(body.get("ended") or "done"),
            exit_code=body.get("exit_code"),
            held_seconds=body.get("held_seconds"),
        )
    if action == "leave":
        return holds.leave(
            place, str(body.get("name") or ""), waited_seconds=body.get("waited_seconds")
        )
    raise ValueError(f"Unknown action {action!r}.")


class EngineHoldBackend:
    """Answers a step's commands from the engine's database, with a store of its own.

    The broker answers on threads of its own; a store's connection is not
    shared between threads, so this one has its own, used one call at a time.
    """

    def __init__(self, store_factory: Callable[[], ForemanStore], place: HoldPlace) -> None:
        self._store_factory = store_factory
        self.place = place
        self._store: ForemanStore | None = None
        self._lock = threading.Lock()

    def __call__(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._store is None:
                self._store = self._store_factory()
            return answer_action(CommandHolds(self._store), self.place, action, body)

    def close(self) -> None:
        with self._lock:
            if self._store is not None:
                self._store.close()
                self._store = None


def _seconds(value: float) -> str:
    return f"{int(value)}s" if float(value).is_integer() else f"{value:.1f}s"


def _number(value: Any) -> float | None:
    try:
        return round(float(value), 1) if value is not None else None
    except (TypeError, ValueError):
        return None


__all__ = [
    "CommandHolds",
    "HoldPlace",
    "HELD",
    "WAITING",
    "REFUSED",
    "UNHELD",
    "clean_limit",
    "answer_action",
    "EngineHoldBackend",
]
