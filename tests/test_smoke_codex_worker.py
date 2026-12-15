"""Check the smoke test's failure paths without invoking a model."""

from pathlib import Path

import pytest

from foreman.runner import AgentEvent, AgentRunConfig, CodexRunner
from scripts.smoke_codex_worker import run_step


@pytest.mark.parametrize(
    ("event_type", "session", "tokens", "error"),
    [
        ("agent.error", "original", 10, "did not complete"),
        ("agent.completed", "different", 10, "preserve the thread"),
        ("agent.completed", "original", 0, "report usage"),
    ],
)
def test_worker_finish_alone_is_insufficient(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    event_type: str,
    session: str,
    tokens: int,
    error: str,
) -> None:
    def run(self, config):
        yield AgentEvent(event_type, {"session_id": session, "token_count": tokens})

    monkeypatch.setattr(CodexRunner, "run", run)
    with pytest.raises(SystemExit, match=error):
        run_step(AgentRunConfig("codex", None, "test", tmp_path, "original", "default"))
