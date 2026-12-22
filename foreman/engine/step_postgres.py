"""The throwaway Postgres a step tests against, for a project that asks (``agent_test_postgres``).

One container for one step, made as the step starts and removed when it ends
(``foreman.store.postgres_container``). An agent's step has one so that it can
run the suite, and the test step has one so that the run that counts does not
depend on how the engine was started.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..domain.settings import REQUIRE_POSTGRES_ENV, TEST_POSTGRES_URL_ENV
from ..store.postgres_container import ContainerLogin, PostgresContainer, PostgresContainerError

logger = logging.getLogger(__name__)


class NoTestPostgres(Exception):
    """A project that gives its steps a Postgres could not be given one."""


def release_quietly(container: Any) -> None:
    """Remove a step's container; a failure is logged, never raised over what ended the step."""

    try:
        container.release()
    except Exception as error:  # noqa: BLE001
        logger.warning("the step's Postgres container was not removed: %s", error)


@contextmanager
def step_postgres(
    label: str,
    *,
    make: Callable[[], PostgresContainer],
    sweep: Callable[[], int],
) -> Iterator[tuple[ContainerLogin, Path]]:
    """A container of the step's own: its login, and the folder its socket is in."""

    container = None
    try:
        # One an engine that died left behind goes first.
        sweep()
        container = make()
        container.ensure_running()
        login = container.create_login(label, create_databases=True)
    except BaseException as exc:
        # Whatever went wrong, what was started goes, and never with an error of its own over this one.
        if container is not None:
            release_quietly(container)
        if isinstance(exc, PostgresContainerError):
            raise NoTestPostgres(
                f"This project gives its steps a Postgres to test against "
                f"(agent_test_postgres) and it could not be made: {exc}"
            ) from exc
        raise
    try:
        yield login, container.socket_dir
    finally:
        release_quietly(container)


def postgres_environment(login: ContainerLogin) -> dict[str, str]:
    """What a step's tests read: where the server is, and that a case may not skip for want of one."""

    return {TEST_POSTGRES_URL_ENV: login.address, REQUIRE_POSTGRES_ENV: "1"}
