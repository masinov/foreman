"""The worker's loop: poll, take a step, run its harness, send what it does.

One step at a time (ADR-0047 section 9). While a step runs, a second thread
sends the events gathered so far and renews the step's lease; the server's
answers tell it when a person stopped the step or the server gave it up.
Events are numbered and kept until the server acknowledges them, so a
connection that drops loses none: they are sent again from the last
acknowledged number.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from ..domain.errors import DatabaseCopyError, ForemanError
from ..domain.gateway import (
    WITHHELD_HOST_PREFIXES,
    gateway_path,
    harness_environment,
    provider_of_backend,
)
from ..domain.workers import MAX_EVENTS_PER_BATCH, POLL_SECONDS, STEP_RENEW_SECONDS
from ..runner import AgentEvent, AgentRunConfig, AgentRunner, AgyRunner, ClaudeCodeRunner, CodexRunner
from ..runner import wire
from ..runner.base import GIVEN_PART_EVENT
from ..runner.command import COMMAND_BACKEND, CommandRunner
from ..runner import sandbox
from ..runner.hold_broker import HoldBroker
from ..runner.process import terminate_all
from .checkouts import CheckoutError, Checkouts, StepKey
from .http import ServerRefused, call_server
from .selfupdate import AHEAD, ROLLBACK_FAILED, SelfUpdate

logger = logging.getLogger("foreman.worker")

#: How often a worker looks whether it was stopped at its machine.
STOPPED_LOOK_SECONDS = 1.0

#: How often gathered events are sent.
FLUSH_SECONDS = 0.3
#: How long to wait before asking again after the server could not be reached.
RETRY_SECONDS = 5.0
#: How long the last events and the step's end are tried for before giving up.
FINISH_PATIENCE_SECONDS = 180.0

Call = Callable[..., dict[str, Any]]


class WorkerStopped(ForemanError):
    """The worker cannot go on: the server does not know its credential any more, or serves a copy."""


class _StepChannel:
    """One running step's line to the server: its events out, renewals, and what comes back."""

    def __init__(
        self,
        *,
        call: Call,
        server: str,
        step_id: str,
        token: str,
        fencing: int,
        renew_seconds: float,
        flush_seconds: float,
        monotonic: Callable[[], float],
    ) -> None:
        self._call = call
        self._server = server
        self._path = f"/worker/steps/{step_id}"
        self._token = token
        self._fencing = fencing
        self._renew_seconds = renew_seconds
        self._flush_seconds = flush_seconds
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._pending: list[dict[str, Any]] = []
        self._next_seq = 1
        #: The server asked for the step to be stopped.
        self.cancel = threading.Event()
        #: The step is not this worker's any more; nothing more is sent.
        self.lost = threading.Event()
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._serve, name="foreman-worker-step", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def hold(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """Pass on a command's ask for a resource (``foreman resource hold``), with the step's credential."""

        return self._call(
            self._server,
            "POST",
            f"{self._path}/holds/{action}",
            {**body, "fencing": self._fencing},
            self._token,
        )

    def add(self, event: AgentEvent) -> None:
        with self._lock:
            self._pending.append(
                {
                    "seq": self._next_seq,
                    "event_type": event.event_type,
                    "payload": event.payload,
                    "timestamp": event.timestamp,
                }
            )
            self._next_seq += 1

    @property
    def interrupted(self) -> bool:
        return self.cancel.is_set() or self.lost.is_set()

    def _post(self, what: str, body: dict[str, Any]) -> dict[str, Any] | None:
        """One call for this step; ``None`` when the server could not be reached."""

        try:
            return self._call(
                self._server,
                "POST",
                f"{self._path}/{what}",
                {"fencing": self._fencing, **body},
                self._token,
            )
        except ServerRefused as exc:
            if exc.unreachable:
                logger.warning("The server could not be reached (%s); trying again.", exc)
                return None
            # The server knows the step and says it is not ours.
            logger.warning("The server refused the step's %s: %s", what, exc)
            self.lost.set()
            return {}

    def flush(self) -> bool:
        """Send what is gathered. False when some of it is still to be sent."""

        with self._lock:
            batch = list(self._pending[:MAX_EVENTS_PER_BATCH])
        if not batch or self.lost.is_set():
            return True
        answer = self._post("events", {"events": batch})
        if answer is None:
            return False
        if answer.get("cancel"):
            self.cancel.set()
        acknowledged = answer.get("acknowledged")
        if isinstance(acknowledged, int):
            with self._lock:
                self._pending = [item for item in self._pending if item["seq"] > acknowledged]
                return not self._pending
        return self.lost.is_set() or self.cancel.is_set()

    def _renew(self) -> None:
        answer = self._post("renew", {})
        if answer and answer.get("cancel"):
            self.cancel.set()

    def _serve(self) -> None:
        last_renewal = self._monotonic()
        while not self._done.wait(self._flush_seconds) and not self.lost.is_set():
            self.flush()
            if self._monotonic() - last_renewal >= self._renew_seconds:
                last_renewal = self._monotonic()
                self._renew()

    def finish(self, result: Mapping[str, Any], *, sleep: Callable[[float], None]) -> None:
        """Send the last events and how the step ended, patiently."""

        self._done.set()
        self._thread.join(timeout=30)
        deadline = self._monotonic() + FINISH_PATIENCE_SECONDS
        while not self.lost.is_set() and not self.cancel.is_set():
            if self.flush():
                break
            if self._monotonic() >= deadline:
                logger.error("The step's last events could not be sent; the server will count it lost.")
                return
            sleep(RETRY_SECONDS)
        while not self.lost.is_set():
            if self._post("finish", {"result": dict(result)}) is not None:
                return
            if self._monotonic() >= deadline:
                logger.error("The step's end could not be sent; the server will count it lost.")
                return
            sleep(RETRY_SECONDS)


class Worker:
    """Runs the steps a Foreman server sends to this machine."""

    def __init__(
        self,
        server: str,
        credential: str,
        *,
        runners: Mapping[str, AgentRunner] | None = None,
        checkouts: Checkouts | None = None,
        pass_env: Sequence[str] = (),
        allow_unsandboxed: bool = False,
        sandbox_available: Callable[[], bool] | None = None,
        stopped: Callable[[], bool] | None = None,
        call: Call = call_server,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        poll_seconds: float = POLL_SECONDS,
        flush_seconds: float = FLUSH_SECONDS,
        self_update: SelfUpdate | None = None,
    ) -> None:
        self.server = server.rstrip("/")
        self.credential = credential
        self.runners: dict[str, AgentRunner] = (
            dict(runners)
            if runners is not None
            else {
                "claude_code": ClaudeCodeRunner(),
                "codex": CodexRunner(),
                "agy": AgyRunner(),
                COMMAND_BACKEND: CommandRunner(),
            }
        )
        #: This worker's own clones and checkouts (ADR-0047 section 6). Without
        #: them it works in the server's checkouts, on the server's machine.
        self.checkouts = checkouts
        #: Variables of this machine its owner gives to every step's harness
        #: (`foreman worker pass-env`): where a program is installed, a
        #: licence server. The short list a harness is started with
        #: (``runner.env``) leaves them out otherwise.
        self.pass_env = tuple(pass_env)
        self.allow_unsandboxed = allow_unsandboxed
        self._sandbox_available = sandbox_available or sandbox.available
        #: Whether the person at this machine has stopped the worker
        #: (``worker.control``): it ends the step it runs and takes no more.
        self._stopped = stopped or (lambda: False)
        self._in_a_step = threading.Event()
        self._stopped_here = threading.Event()
        self._said_stopped = False
        self._call = call
        self._sleep = sleep
        self._monotonic = monotonic
        self.poll_seconds = poll_seconds
        self.flush_seconds = flush_seconds
        #: Keeps this worker's own checkout at the server's commit between
        #: steps (``--self-update``); ``None``: never.
        self.self_update = self_update
        #: The commit the server said it runs, at its last answer to a poll.
        self.server_commit: str | None = None
        #: The checkout was updated: the program must start again (``run`` returned for it).
        self.restart_wanted = False

    def run(self, stop: threading.Event | None = None, *, once: bool = False) -> int:
        """Take steps until ``stop`` is set (or one was run, with ``once``); how many ran."""

        stop = stop or threading.Event()
        done = threading.Event()
        watcher = threading.Thread(
            target=self._watch_for_a_stop, args=(stop, done), name="foreman-worker-stop", daemon=True
        )
        watcher.start()
        ran = 0
        try:
            while not stop.is_set():
                if self._held():
                    stop.wait(STOPPED_LOOK_SECONDS)
                    continue
                offered = self._poll()
                if offered is None:
                    if not self._held() and self._updated_between_steps():
                        break
                    continue
                if self._held():
                    continue
                if self.run_step(str(offered["id"])):
                    ran += 1
                    if once:
                        break
        finally:
            done.set()
        return ran

    def _held(self) -> bool:
        """Whether the worker is stopped at its machine; says so once each time it is."""

        stopped = self._stopped()
        if stopped and not self._said_stopped:
            logger.info(
                "Stopped at this machine: no step is taken. `foreman worker resume` lifts it."
            )
        elif self._said_stopped and not stopped:
            logger.info("Resumed: waiting for steps.")
        self._said_stopped = stopped
        return stopped

    def _watch_for_a_stop(self, stop: threading.Event, done: threading.Event) -> None:
        """End the running step, and everything it started, when the worker is stopped here.

        The harness's processes are ended directly, so a silent harness does
        not delay it; that is repeated while the step is still there, for a
        harness that was only starting.
        """

        while not stop.is_set() and not done.is_set():
            if self._in_a_step.is_set() and self._stopped():
                if not self._stopped_here.is_set():
                    logger.info("Stopped at this machine: ending the running step.")
                self._stopped_here.set()
                terminate_all(grace_seconds=2.0)
            done.wait(STOPPED_LOOK_SECONDS)

    def _poll(self) -> dict[str, Any] | None:
        try:
            answer = self._call(
                self.server,
                "POST",
                "/worker/poll",
                {"wait_seconds": self.poll_seconds},
                self.credential,
                timeout=self.poll_seconds + 20,
            )
        except ServerRefused as exc:
            if exc.status in (401, 403):
                raise WorkerStopped(
                    f"The server does not accept this worker's credential: {exc} "
                    "It was revoked, or this machine was never enrolled there."
                ) from exc
            if exc.code == DatabaseCopyError.code:
                raise WorkerStopped(str(exc)) from exc
            logger.warning("Asking for a step failed (%s); trying again.", exc)
            self._sleep(RETRY_SECONDS)
            return None
        code = answer.get("server_code")
        commit = code.get("commit") if isinstance(code, dict) else None
        self.server_commit = commit if isinstance(commit, str) and commit else None
        step = answer.get("step")
        return step if isinstance(step, dict) and step.get("id") else None

    def _updated_between_steps(self) -> bool:
        """With ``--self-update``, and no step running: bring the checkout to the server's commit.

        True when it was updated and the program must start again. What was
        done is written to the log and sent to the server.
        """

        if self.self_update is None or self._in_a_step.is_set():
            return False
        outcome = self.self_update.consider(self.server_commit)
        if outcome is None or not (outcome.reported or outcome.outcome == AHEAD):
            return False
        if outcome.updated or outcome.outcome == AHEAD:
            logger.info("%s", outcome.message)
        elif outcome.outcome == ROLLBACK_FAILED:
            logger.error("%s", outcome.message)
        else:
            logger.warning("%s", outcome.message)
        if outcome.reported:
            try:
                self._call(
                    self.server, "POST", "/worker/self-update", outcome.to_dict(), self.credential
                )
            except ServerRefused as exc:
                logger.warning("The server was not told of the update: %s", exc)
        if outcome.updated:
            self.restart_wanted = True
        return outcome.updated

    def run_step(self, step_id: str) -> bool:
        """Take one offered step and run it to its end. False when another worker took it."""

        try:
            acquired = self._call(
                self.server, "POST", f"/worker/steps/{step_id}/acquire", {}, self.credential
            )
        except ServerRefused as exc:
            logger.info("The step %s was not taken: %s", step_id, exc)
            if exc.unreachable:
                # The step still waits, and a poll offers it again at once.
                self._sleep(RETRY_SECONDS)
            return False
        channel = _StepChannel(
            call=self._call,
            server=self.server,
            step_id=step_id,
            token=str(acquired["step_token"]),
            fencing=int(acquired["fencing"]),
            renew_seconds=float(acquired.get("renew_seconds") or STEP_RENEW_SECONDS),
            flush_seconds=self.flush_seconds,
            monotonic=self._monotonic,
        )
        channel.start()
        self._stopped_here.clear()
        self._in_a_step.set()
        # Whose step it is: its task, or the sprint's workflow instance it
        # belongs to when it has no task. Its checkout is kept under that name.
        owner = str(acquired.get("task_id") or acquired.get("instance_id") or "")
        kind = "task" if acquired.get("task_id") else "workflow instance"
        logger.info("Running step %s (%s %s).", step_id, kind, owner)
        config_data = acquired.get("config") or {}
        checkout = None
        result: dict[str, Any] | None = None
        repository = config_data.get("repository")
        if self.checkouts is not None and isinstance(repository, dict):
            try:
                checkout = self.checkouts.open(
                    step=StepKey(step_id, str(acquired["step_token"]), int(acquired["fencing"])),
                    project_id=str(acquired.get("project_id") or ""),
                    task_id=owner,
                    repository=repository,
                )
            except CheckoutError as exc:
                from ..runner import PreflightError

                result = wire.failure_to_wire(PreflightError(str(exc)))
        if result is None:
            result = self._run_harness(
                config_data, channel, acquired.get("gateway") or {}, checkout
            )
        self._in_a_step.clear()
        if channel.cancel.is_set():
            result = wire.cancelled()
        elif self._stopped_here.is_set():
            result = wire.cancelled("it was stopped at the worker's machine (`foreman worker stop`)")
        if checkout is not None:
            try:
                if not channel.interrupted:
                    # Also after a failure: what the agent committed before
                    # it is the task's work, as it is on the server's disk.
                    checkout.send_commits()
            except CheckoutError as exc:
                logger.error("%s", exc)
                if result.get("outcome") == wire.COMPLETED:
                    result = wire.failure_to_wire(RuntimeError(str(exc)))
            finally:
                checkout.close()
        channel.finish(result, sleep=self._sleep)
        logger.info("Step %s ended: %s.", step_id, "lost" if channel.lost.is_set() else result["outcome"])
        return True

    def through_gateway(self, config: AgentRunConfig, gateway: Mapping[str, Any]) -> AgentRunConfig:
        """The step as its harness is started: pointed at the server's gateway when it has one.

        The server says which providers it holds a key for. For a harness
        that speaks one of them, the model's address becomes the server's
        relay and its key the step's gateway credential, and this machine's
        own keys for that model are kept from the harness. Without one the
        harness runs with whatever sign-in this machine has.
        """

        provider = provider_of_backend(config.backend)
        token = gateway.get("token")
        if provider is None or not token or provider.name not in (gateway.get("providers") or ()):
            return config
        environment = harness_environment(
            provider, base_url=f"{self.server}/api/v1{gateway_path(provider)}", token=str(token)
        )
        return replace(
            config,
            env={**config.env, **environment},
            withheld_host_env=WITHHELD_HOST_PREFIXES.get(provider.name, ()),
        )

    def with_machine_env(
        self, config: AgentRunConfig, host: Mapping[str, str] | None = None
    ) -> AgentRunConfig:
        """The step with this machine's passed variables; what the server set wins."""

        source = os.environ if host is None else host
        passed = {name: source[name] for name in self.pass_env if name in source}
        return replace(config, env={**passed, **config.env}) if passed else config

    def without_sandbox(self, config: AgentRunConfig) -> AgentRunConfig | None:
        """The step with its sandbox taken off, when that is allowed here; else ``None``.

        Three things must hold: the project said the step may run so, this
        machine's owner said so too, and the machine cannot start the sandbox.
        A machine that has the sandbox always uses it.
        """

        if config.sandbox is None or not config.sandbox_optional or not self.allow_unsandboxed:
            return None
        if self._sandbox_available():
            return None
        return replace(config, sandbox=None)

    def _run_harness(
        self,
        config_data: dict[str, Any],
        channel: _StepChannel,
        gateway: Mapping[str, Any] | None = None,
        checkout: Any = None,
    ) -> dict[str, Any]:
        try:
            config = self.through_gateway(wire.config_from_wire(config_data), gateway or {})
            config = self.with_machine_env(config)
            if checkout is not None:
                config = checkout.configure(config)
                for part in getattr(checkout, "added", ()):
                    # What was added to the text after the server recorded it.
                    channel.add(
                        AgentEvent(
                            GIVEN_PART_EVENT,
                            {"name": part.name, "text": part.text, "place": part.place, "by": "worker"},
                        )
                    )
            unsandboxed = self.without_sandbox(config)
            if unsandboxed is not None:
                config = unsandboxed
                channel.add(
                    AgentEvent(
                        "agent.unsandboxed",
                        {
                            "message": "This step ran without a sandbox: the worker's machine has "
                            "none, and both the project (sandboxed_steps_run_on=worker_unsandboxed) "
                            "and the worker's owner (foreman worker allow-unsandboxed) allow it."
                        },
                    )
                )
        except (KeyError, TypeError, ValueError) as exc:
            return wire.failure_to_wire(RuntimeError(f"The worker could not read the step: {exc}"))
        runner = self.runners.get(config.backend)
        if runner is None:
            from ..runner import PreflightError

            return wire.failure_to_wire(
                PreflightError(f"This worker has no harness for the backend {config.backend!r}.")
            )
        # Where the agent's `foreman resource hold` asks: this worker, which
        # passes it to the server with the step's credential (ADR-0051 R3).
        broker = HoldBroker(channel.hold).start()
        config = replace(config, env={**config.env, **broker.env()})
        try:
            return self._stream_harness(runner, config, channel)
        finally:
            broker.close()

    def _stream_harness(self, runner: Any, config: AgentRunConfig, channel: _StepChannel) -> dict[str, Any]:
        events = runner.run(config)
        try:
            for event in events:
                if channel.interrupted or self._stopped_here.is_set():
                    break
                if event.event_type == "agent.tick":
                    # The harness's sign of life; the server makes its own.
                    continue
                channel.add(event)
            return wire.completed()
        except Exception as exc:  # noqa: BLE001 - every failure of a harness is reported, none ends the worker
            return wire.failure_to_wire(exc)
        finally:
            close = getattr(events, "close", None)
            if close is not None:
                # Stops the harness's process when the step was interrupted.
                close()


def run_until_interrupted(worker: Worker, *, once: bool = False, wake_seconds: float = 0.5) -> int:
    """Run ``worker`` until it ends or the program is told to stop; how many steps ran.

    The worker runs on a thread of its own and the main thread only waits in
    short turns. A signal's handler runs between two of the main thread's
    instructions, and on Windows a wait is not cut short for it: a main
    thread inside a 50-second poll answered Ctrl-C when the poll came back.
    What the handler raises (``EngineShutdown``, ``KeyboardInterrupt``) is
    raised here, after the worker has been given a moment to end its step.
    """

    stop = threading.Event()
    ended: dict[str, Any] = {}

    def work() -> None:
        try:
            ended["ran"] = worker.run(stop, once=once)
        except BaseException as exc:  # noqa: BLE001 - raised again on the main thread
            ended["error"] = exc

    thread = threading.Thread(target=work, name="foreman-worker", daemon=True)
    thread.start()
    try:
        while thread.is_alive():
            thread.join(wake_seconds)
    except BaseException:
        stop.set()
        thread.join(5.0)
        raise
    if "error" in ended:
        raise ended["error"]
    return int(ended.get("ran", 0))
