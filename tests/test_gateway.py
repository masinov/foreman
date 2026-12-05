"""The model gateway (ADR-0047 section 7): model keys stay on the server."""

from __future__ import annotations

import io
import json
import stat
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.cli import main
from foreman.domain.gateway import (
    ANTHROPIC,
    UsageMeter,
    configured_providers,
    gateway_config_path,
    remove_provider_key,
    set_provider_key,
    upstream_of,
)
from foreman.domain.people import instant_text
from foreman.domain.workers import STEP_LEASE_SECONDS, WorkerStep
from foreman.mutations import workers
from foreman.runner.env import agent_environment
from foreman.runner.worker_steps import _for_a_worker
from foreman.store import ForemanStore
from foreman.worker import Worker

from sign_in_support import SignedIn, add_signed_in_person
from test_workers import BASE, _config, _enrolled, _project_and_task

SERVER_KEY = "sk-the-servers-own-key"
RELAY = f"{BASE}/gateway/anthropic"


@pytest.fixture(autouse=True)
def _a_configuration_of_its_own(tmp_path, monkeypatch):
    """No test reads this machine's gateway file or its environment's key."""

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(ANTHROPIC.key_env, raising=False)
    monkeypatch.delenv(ANTHROPIC.url_env, raising=False)


def _stream(*events: dict) -> bytes:
    return b"".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode() for event in events
    )


ANSWER = _stream(
    {
        "type": "message_start",
        "message": {
            "model": "a-model",
            "usage": {
                "input_tokens": 12,
                "output_tokens": 1,
                "cache_creation_input_tokens": 300,
                "cache_read_input_tokens": 4000,
            },
        },
    },
    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello"}},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 7}},
    {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 40}},
    {"type": "message_stop"},
)


class _Provider:
    """A model API that records what reaches it and answers as told."""

    def __init__(self, answer: bytes = ANSWER, content_type: str = "text/event-stream") -> None:
        self.requests: list[httpx.Request] = []
        self.answer = answer
        self.content_type = content_type
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answer

        async def pieces():
            # Cut where no event ends, as a network does.
            for start in range(0, len(answer), 37):
                yield answer[start : start + 37]

        return httpx.Response(
            self.status,
            headers={"content-type": self.content_type, "request-id": "req_1"},
            content=pieces(),
        )


def _app_with(database: str, provider: _Provider):
    app = create_dashboard_app(database)
    app.state.gateway_transport = httpx.MockTransport(provider)
    return app


def _running_step(database: str, app, *, env: dict[str, str] | None = None):
    """A step a worker has taken: the acquire answer, and its task."""

    with ForemanStore(database) as store:
        store.initialize()
        project, task = _project_and_task(store)
        _, credential = _enrolled(store)
        step = store.queue_worker_step(
            WorkerStep(
                id=f"wstep-{task.id}",
                project_id=project.id,
                task_id=task.id,
                backend="claude_code",
                # What the engine's runner sends.
                config=_for_a_worker(_config(env=env or {})),
            )
        )
    acquired = TestClient(app, base_url="https://testserver").post(
        f"{BASE}/worker/steps/{step.id}/acquire",
        headers={"Authorization": f"Bearer {credential}"},
    )
    assert acquired.status_code == 200, acquired.text
    return acquired.json(), task


def _ask(app, token: str | None, **kwargs):
    headers = {"anthropic-version": "2023-06-01", "anthropic-beta": "a-beta,another"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    headers.update(kwargs.pop("headers", {}))
    return TestClient(app, base_url="https://testserver").post(
        kwargs.pop("path", f"{RELAY}/v1/messages?beta=true"),
        json={"model": "a-model", "stream": True, "messages": []},
        headers=headers,
    )


# --- Reading an answer's tokens ---------------------------------------------------


def test_a_streams_tokens_are_its_running_totals_however_it_is_cut() -> None:
    for size in (1, 5, 64, len(ANSWER)):
        meter = UsageMeter("text/event-stream; charset=utf-8")
        for start in range(0, len(ANSWER), size):
            meter.feed(ANSWER[start : start + size])
        usage = meter.close()

        assert usage is not None
        assert (usage.model, usage.input_tokens, usage.output_tokens) == ("a-model", 12, 40)
        assert (usage.cache_creation_input_tokens, usage.cache_read_input_tokens) == (300, 4000)


def test_an_answer_that_is_not_a_stream_carries_its_tokens_in_its_body() -> None:
    meter = UsageMeter("application/json")
    meter.feed(b'{"model": "a-model", "usage": {"input_tokens": 3, ')
    meter.feed(b'"output_tokens": 9}}')
    usage = meter.close()

    assert usage is not None and (usage.input_tokens, usage.output_tokens) == (3, 9)
    assert UsageMeter("application/json").close() is None
    not_json = UsageMeter("application/json")
    not_json.feed(b"<html>")
    assert not_json.close() is None


# --- The server's key -------------------------------------------------------------


def test_the_servers_key_is_kept_for_its_user_alone_and_the_environment_wins(tmp_path) -> None:
    assert upstream_of(ANTHROPIC) is None and configured_providers() == []

    path = set_provider_key(ANTHROPIC, " sk-in-the-file \n")

    assert path == gateway_config_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    held = upstream_of(ANTHROPIC)
    assert held is not None and (held.api_key, held.key_from) == ("sk-in-the-file", "file")
    assert held.base_url == "https://api.anthropic.com"
    assert configured_providers() == ["anthropic"]

    set_provider_key(ANTHROPIC, "sk-in-the-file", base_url="https://proxy.example/anthropic/")
    assert upstream_of(ANTHROPIC).base_url == "https://proxy.example/anthropic"
    from_environment = upstream_of(
        ANTHROPIC, environ={ANTHROPIC.key_env: "sk-in-the-environment"}
    )
    assert (from_environment.api_key, from_environment.key_from) == (
        "sk-in-the-environment",
        "environment",
    )

    assert remove_provider_key(ANTHROPIC) is True
    assert remove_provider_key(ANTHROPIC) is False
    assert upstream_of(ANTHROPIC) is None and not path.exists()


def test_the_keys_variable_is_never_one_an_agent_is_started_with() -> None:
    environment = agent_environment(host={ANTHROPIC.key_env: SERVER_KEY, "PATH": "/bin"})

    assert ANTHROPIC.key_env not in environment
    assert SERVER_KEY not in environment.values()


# --- The relay --------------------------------------------------------------------


def test_a_steps_agent_reaches_its_model_with_the_servers_key_and_its_tokens_are_counted(
    database: str, monkeypatch
) -> None:
    monkeypatch.setenv(ANTHROPIC.key_env, SERVER_KEY)
    provider = _Provider()
    app = _app_with(database, provider)
    acquired, task = _running_step(database, app)
    token = acquired["gateway"]["token"]

    assert acquired["gateway"]["providers"] == ["anthropic"]
    assert token.startswith("fmg_") and token != acquired["step_token"]

    answer = _ask(app, token, headers={"Cookie": "a=b", "X-Foreman-Token": "nothing"})

    assert answer.status_code == 200
    assert answer.content == ANSWER
    assert answer.headers["content-type"] == "text/event-stream"
    assert answer.headers["request-id"] == "req_1"
    sent = provider.requests[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages?beta=true"
    assert sent.headers["x-api-key"] == SERVER_KEY
    assert sent.headers["anthropic-version"] == "2023-06-01"
    assert sent.headers["anthropic-beta"] == "a-beta,another"
    assert "authorization" not in sent.headers and "cookie" not in sent.headers
    assert "x-foreman-token" not in sent.headers
    assert token not in str(sent.headers)
    assert json.loads(sent.content)["model"] == "a-model"

    # The provider's own header for a key is taken as well.
    again = _ask(app, None, headers={"x-api-key": token})
    assert again.status_code == 200

    with ForemanStore(database) as store:
        (row,) = store.gateway_usage_by_task(task.project_id)
    assert (row["task_id"], row["model"], row["requests"], row["steps"]) == (task.id, "a-model", 2, 1)
    assert (row["input_tokens"], row["output_tokens"]) == (24, 80)
    assert (row["cache_creation_input_tokens"], row["cache_read_input_tokens"]) == (600, 8000)


def test_the_providers_refusal_is_passed_back_as_it_is_and_counts_nothing(
    database: str, monkeypatch
) -> None:
    monkeypatch.setenv(ANTHROPIC.key_env, SERVER_KEY)
    body = b'{"type":"error","error":{"type":"rate_limit_error","message":"Slow down."}}'
    provider = _Provider(body, "application/json")
    provider.status = 429
    app = _app_with(database, provider)
    acquired, task = _running_step(database, app)

    answer = _ask(app, acquired["gateway"]["token"])

    assert answer.status_code == 429 and answer.content == body
    with ForemanStore(database) as store:
        assert store.gateway_usage_by_task() == []


def test_only_the_gateway_credential_of_a_running_step_opens_the_relay(
    database: str, monkeypatch
) -> None:
    monkeypatch.setenv(ANTHROPIC.key_env, SERVER_KEY)
    provider = _Provider()
    app = _app_with(database, provider)
    acquired, _ = _running_step(database, app)
    token = acquired["gateway"]["token"]

    for presented in (None, acquired["step_token"], "fmg_never-given", "sk-a-real-looking-key"):
        refused = _ask(app, presented)
        assert refused.status_code == 401, presented
        assert refused.json()["error"]["type"] == "authentication_error"
    # A signed-in person is not a step either.
    signed_in = SignedIn(app, add_signed_in_person(database))
    assert _ask(signed_in, None).status_code == 401

    # What the gateway lets through is a list.
    for path in ("v1/files", "v1/messages/batches", "v1/organizations/api_keys"):
        assert _ask(app, token, path=f"{RELAY}/{path}").status_code == 404
    assert _ask(app, token, path=f"{BASE}/gateway/openai/v1/responses").status_code == 404

    # It opens nothing else of the server.
    client = TestClient(app, base_url="https://testserver")
    bearer = {"Authorization": f"Bearer {token}"}
    assert client.get(f"{BASE}/projects", headers=bearer).status_code == 403
    assert client.post(f"{BASE}/worker/poll", json={}, headers=bearer).status_code == 403
    step_route = f"{BASE}/worker/steps/{acquired['id']}/finish"
    finish = {"fencing": acquired["fencing"], "result": {"outcome": "completed"}}
    assert client.post(step_route, json=finish, headers=bearer).status_code == 403

    assert provider.requests == []
    assert _ask(app, token).status_code == 200

    # The step ends: its agent reaches no model any more.
    with ForemanStore(database) as store:
        store.close_worker_step(acquired["id"], instant_text(datetime.now(timezone.utc)))
    assert _ask(app, token).status_code == 401
    assert len(provider.requests) == 1


def test_a_step_whose_worker_stopped_renewing_reaches_no_model(database: str, monkeypatch) -> None:
    monkeypatch.setenv(ANTHROPIC.key_env, SERVER_KEY)
    app = _app_with(database, _Provider())
    acquired, _ = _running_step(database, app)
    later = datetime.now(timezone.utc) + timedelta(seconds=STEP_LEASE_SECONDS + 5)

    with ForemanStore(database) as store:
        token = acquired["gateway"]["token"]
        assert workers.step_of_gateway_token(store, token) is not None
        assert workers.step_of_gateway_token(store, token, now=lambda: later) is None


def test_without_a_key_the_server_offers_no_gateway(database: str) -> None:
    app = _app_with(database, _Provider())
    acquired, _ = _running_step(database, app)

    assert acquired["gateway"] == {"providers": [], "token": None}


def test_a_key_removed_while_a_step_runs_is_said_plainly(database: str, monkeypatch) -> None:
    monkeypatch.setenv(ANTHROPIC.key_env, SERVER_KEY)
    app = _app_with(database, _Provider())
    acquired, _ = _running_step(database, app)
    monkeypatch.delenv(ANTHROPIC.key_env)

    answer = _ask(app, acquired["gateway"]["token"])

    assert answer.status_code == 503
    assert "foreman gateway set-key anthropic" in answer.json()["error"]["message"]


def test_a_provider_that_cannot_be_reached_is_an_error_of_the_gateway(
    database: str, monkeypatch
) -> None:
    monkeypatch.setenv(ANTHROPIC.key_env, SERVER_KEY)

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    app = create_dashboard_app(database)
    app.state.gateway_transport = httpx.MockTransport(unreachable)
    acquired, _ = _running_step(database, app)

    answer = _ask(app, acquired["gateway"]["token"])

    assert answer.status_code == 502
    assert SERVER_KEY not in answer.text


# --- What a worker is sent, and what it starts its harness with --------------------


def test_no_model_key_is_in_what_a_worker_is_sent(database: str, monkeypatch) -> None:
    monkeypatch.setenv(ANTHROPIC.key_env, SERVER_KEY)
    app = _app_with(database, _Provider())

    acquired, _ = _running_step(
        database,
        app,
        env={"ANTHROPIC_API_KEY": SERVER_KEY, "OPENAI_API_KEY": "sk-other", "MY_SETTING": "kept"},
    )

    assert acquired["config"]["env"] == {"MY_SETTING": "kept"}
    assert SERVER_KEY not in json.dumps(acquired)
    with ForemanStore(database) as store:
        assert SERVER_KEY not in json.dumps(store.get_worker_step(acquired["id"]).config)


def test_a_worker_points_its_harness_at_the_gateway_and_keeps_its_own_keys_from_it() -> None:
    worker = Worker("https://foreman.example/", "fmw_x", runners={})
    config = _config(env={"MY_SETTING": "kept"})

    through = worker.through_gateway(config, {"providers": ["anthropic"], "token": "fmg_abc"})

    assert through.env == {
        "MY_SETTING": "kept",
        "ANTHROPIC_BASE_URL": "https://foreman.example/api/v1/gateway/anthropic",
        "ANTHROPIC_AUTH_TOKEN": "fmg_abc",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    started_with = agent_environment(
        through.env,
        host={
            "PATH": "/bin",
            "ANTHROPIC_API_KEY": "sk-this-machines-own",
            "ANTHROPIC_BASE_URL": "https://elsewhere.example",
            "CLAUDE_CODE_OAUTH_TOKEN": "a-sign-in",
            "CLAUDE_CODE_USE_BEDROCK": "1",
            "CLAUDE_CONFIG_DIR": "/home/someone/.claude",
        },
        withheld=through.withheld_host_env,
    )
    assert started_with["ANTHROPIC_BASE_URL"] == "https://foreman.example/api/v1/gateway/anthropic"
    assert started_with["ANTHROPIC_AUTH_TOKEN"] == "fmg_abc"
    assert started_with["CLAUDE_CONFIG_DIR"] == "/home/someone/.claude"
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK"):
        assert name not in started_with

    # No gateway on the server, or a harness that speaks another API: as before.
    assert worker.through_gateway(config, {"providers": [], "token": None}) is config
    assert worker.through_gateway(config, {}) is config
    codex = _config(backend="codex")
    assert worker.through_gateway(codex, {"providers": ["anthropic"], "token": "fmg_abc"}) is codex


# --- What a person sees ------------------------------------------------------------


def test_only_an_administrator_sees_the_gateway_and_never_its_key(
    database: str, monkeypatch
) -> None:
    monkeypatch.setenv(ANTHROPIC.key_env, SERVER_KEY)
    with ForemanStore(database) as store:
        store.initialize()
    app = create_dashboard_app(database)
    ada = TestClient(
        SignedIn(app, add_signed_in_person(database, login="ada")), base_url="https://testserver"
    )
    bob = TestClient(
        SignedIn(app, add_signed_in_person(database, login="bob", administrator=False)),
        base_url="https://testserver",
    )

    seen = ada.get(f"{BASE}/gateway")
    assert seen.status_code == 200
    assert seen.json()["providers"][0]["configured"] is True
    assert SERVER_KEY not in seen.text
    assert bob.get(f"{BASE}/gateway").status_code == 403


def test_the_terminal_keeps_a_key_shows_the_gateway_and_what_it_counted(
    database: str, capsys, monkeypatch
) -> None:
    with ForemanStore(database) as store:
        store.initialize()

    assert main(["gateway", "status", "--db", database]) == 0
    assert "anthropic: no key" in capsys.readouterr().out

    monkeypatch.setattr("sys.stdin", io.StringIO(SERVER_KEY + "\n"))
    assert main(["gateway", "set-key", "anthropic"]) == 0
    said = capsys.readouterr().out
    assert SERVER_KEY not in said and str(gateway_config_path()) in said
    assert upstream_of(ANTHROPIC).api_key == SERVER_KEY

    assert main(["gateway", "status", "--db", database]) == 0
    said = capsys.readouterr().out
    assert "anthropic: key held" in said and SERVER_KEY not in said

    provider = _Provider()
    app = _app_with(database, provider)
    acquired, task = _running_step(database, app)
    assert _ask(app, acquired["gateway"]["token"]).status_code == 200
    assert provider.requests[0].headers["x-api-key"] == SERVER_KEY

    assert main(["gateway", "usage", task.project_id, "--db", database]) == 0
    said = capsys.readouterr().out
    assert "a-model" in said and "input 12 | output 40" in said
    assert main(["gateway", "usage", "--db", database, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["totals"]["cache_read_input_tokens"] == 4000

    assert main(["gateway", "remove-key", "anthropic"]) == 0
    assert upstream_of(ANTHROPIC) is None
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert main(["gateway", "set-key", "anthropic"]) == 1
