"""Run two real Codex worker steps against an in-memory Foreman server stand-in."""

from __future__ import annotations

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from foreman.domain.sandbox import SandboxPolicy
from foreman.runner import AgentRunConfig, wire
from foreman.worker.program import Worker


def run_step(config: AgentRunConfig) -> str:
    events: list[dict[str, Any]] = []
    result: dict[str, Any] = {}

    def call(
        server: str, method: str, path: str, body: dict[str, Any], token: str
    ) -> dict[str, Any]:
        action = path.rsplit("/", 1)[-1]
        if action == "acquire":
            return {
                "step_token": "local",
                "fencing": 1,
                "task_id": "smoke",
                "config": wire.config_to_wire(config),
            }
        if action == "events":
            events.extend(body["events"])
            return {"acknowledged": events[-1]["seq"]}
        if action == "finish":
            result.update(body["result"])
        elif action != "renew":
            raise ValueError(f"Unexpected worker request {action}")
        return {}

    worker = Worker("https://worker.invalid", "local", call=call)
    worker.run_step(uuid4().hex)
    if result.get("outcome") != wire.COMPLETED:
        raise SystemExit(
            f"Worker failed: {result.get('failure', {}).get('kind', 'cancelled')}"
        )
    if not events or events[-1]["event_type"] != "agent.completed":
        raise SystemExit("Codex did not complete the turn.")
    payload = events[-1]["payload"]
    session = payload.get("session_id")
    if not session or (config.session_id and session != config.session_id):
        raise SystemExit("Codex did not preserve the thread.")
    if not payload.get("token_count"):
        raise SystemExit("Codex did not report usage.")
    print(
        f"Turn completed in {payload['duration_ms']} ms. Reported thread tokens {payload['token_count']}."
    )
    return session


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="Defaults to the worker's Codex model.")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="foreman-smoke-") as directory:
        root = Path(directory).resolve()
        marker = uuid4().hex
        session = None
        for prompt, expected in (
            (
                f"Remember {marker} for the next turn. Write only ready to result.txt. "
                "Keep the identifier out of the file.",
                "ready",
            ),
            (
                "Replace result.txt with only the identifier I asked you to remember.",
                marker,
            ),
        ):
            session = run_step(
                AgentRunConfig(
                    backend="codex",
                    model=args.model,
                    prompt=prompt,
                    working_dir=root,
                    session_id=session,
                    permission_mode="default",
                    sandbox=SandboxPolicy(),
                    timeout_seconds=120,
                )
            )
            target = root / "result.txt"
            if (
                target.is_symlink()
                or not target.is_file()
                or target.read_text().strip() != expected
            ):
                raise SystemExit("Unexpected workspace result.")
    print("Codex worker edit and resume passed.")


if __name__ == "__main__":
    main()
