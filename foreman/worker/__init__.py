"""The worker: the program that runs steps for a Foreman server (ADR-0047 section 4).

It runs on the machine where the harness must run, connects out to the
server, and needs nothing of the server's but its address and the credential
it enrolled with: no database, no forge credential.
"""

from .http import ServerRefused, call_server
from .program import Worker, WorkerStopped, run_until_interrupted
from .state import WorkerState, read_worker_state, remove_worker_state, write_worker_state

__all__ = [
    "ServerRefused",
    "Worker",
    "WorkerState",
    "WorkerStopped",
    "call_server",
    "read_worker_state",
    "remove_worker_state",
    "run_until_interrupted",
    "write_worker_state",
]
