"""How a record names who acted (ADR-0050 section 4).

``actor`` is one of ``person:<id>``, ``agent:<role>``, ``worker:<id>``,
``engine`` and ``token:<id>``. The columns that name who did something
(``created_by``, ``decided_by``, ``paused_by``...) hold that text, and so
does ``by`` in an audit event. A record written before people signed in, or
at the server's terminal until the CLI signs in, holds what it held: the
word ``human`` or an operating system user's name, shown as written.
"""

from __future__ import annotations

import re

PERSON_PREFIX = "person:"
TOKEN_PREFIX = "token:"
AGENT_PREFIX = "agent:"
WORKER_PREFIX = "worker:"
ENGINE = "engine"

#: An actor that names a person or a token by id, and nothing else.
NAMED_BY_ID = re.compile(r"^(person|token):([A-Za-z0-9_-]+)$")


def person_actor(person_id: str) -> str:
    return f"{PERSON_PREFIX}{person_id}"


def token_actor(token_id: str) -> str:
    return f"{TOKEN_PREFIX}{token_id}"


def agent_actor(role_id: str) -> str:
    return f"{AGENT_PREFIX}{role_id}"


def person_id_of(actor: str | None) -> str | None:
    """The person an actor names, or ``None`` when it names something else."""

    if actor and actor.startswith(PERSON_PREFIX):
        return actor[len(PERSON_PREFIX) :] or None
    return None
