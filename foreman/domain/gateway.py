"""The model gateway (ADR-0047 section 7): model keys stay on the server.

An agent that runs on a worker reaches its model through a relay on the
server. The worker's harness is pointed at the relay by its base URL and
given a credential of its own that opens the relay and nothing else; the
relay puts the server's key on the request, sends it to the model's API and
passes the answer back as it arrives, counting the tokens on the way.

This module names what the sides share: the providers the gateway relays to
and the routes of each it lets through, the gateway credential of one step,
where the server keeps its keys, what a harness is started with to use the
gateway, and how the tokens of an answer are read.
"""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import tomlkit

from .database_config import config_dir
from .errors import ForemanError

#: The gateway credential of one step: an agent's harness holds it while the
#: step runs. It opens the relay and no other route.
GATEWAY_TOKEN_PREFIX = "fmg_"
_SECRET_BYTES = 32

GATEWAY_FILENAME = "gateway.toml"

#: The largest request the relay takes (a prompt with images is a few MB).
MAX_REQUEST_BYTES = 64 * 1024 * 1024
#: The most of an answer that is not a stream that is kept to read its tokens.
MAX_METERED_BYTES = 16 * 1024 * 1024


class GatewayError(ForemanError):
    """The gateway's configuration cannot be read or written. The message says why."""


@dataclass(frozen=True)
class Provider:
    """A model API the gateway relays to."""

    name: str
    default_url: str
    #: The server's environment variable that holds the key. Its name does
    #: not start with the provider's own prefix, so it is never among the
    #: variables an agent's process is started with (``runner.env``).
    key_env: str
    url_env: str
    #: The backends whose harness speaks this API.
    backends: tuple[str, ...]
    #: What is let through: a method and a path of the provider's API.
    routes: tuple[tuple[str, str], ...]
    #: The route whose answers carry the tokens that are counted.
    metered_path: str

    def allows(self, method: str, path: str) -> bool:
        return (method.upper(), path.strip("/")) in self.routes


ANTHROPIC = Provider(
    name="anthropic",
    default_url="https://api.anthropic.com",
    key_env="FOREMAN_GATEWAY_ANTHROPIC_API_KEY",
    url_env="FOREMAN_GATEWAY_ANTHROPIC_URL",
    backends=("claude_code",),
    routes=(
        ("POST", "v1/messages"),
        ("POST", "v1/messages/count_tokens"),
        ("GET", "v1/models"),
    ),
    metered_path="v1/messages",
)

PROVIDERS: dict[str, Provider] = {ANTHROPIC.name: ANTHROPIC}


def provider_of_backend(backend: str) -> Provider | None:
    for provider in PROVIDERS.values():
        if backend in provider.backends:
            return provider
    return None


def mint_gateway_token() -> str:
    return GATEWAY_TOKEN_PREFIX + secrets.token_urlsafe(_SECRET_BYTES)


def looks_like_gateway_token(presented: str | None) -> bool:
    return bool(presented) and presented.strip().startswith(GATEWAY_TOKEN_PREFIX)


# The server's keys -----------------------------------------------------------


@dataclass(frozen=True)
class Upstream:
    """Where one provider's requests go, and the key they carry."""

    provider: Provider
    base_url: str
    api_key: str
    #: ``environment`` or ``file``: where the key was read from.
    key_from: str


def gateway_config_path() -> Path:
    return config_dir() / GATEWAY_FILENAME


def _read_file(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise GatewayError(f"The gateway's file {path} cannot be read: {exc}") from exc
    try:
        return dict(tomlkit.parse(text).unwrap())
    except Exception as exc:  # noqa: BLE001 - tomlkit raises several kinds
        raise GatewayError(f"The gateway's file {path} is not valid TOML: {exc}") from exc


def upstream_of(
    provider: Provider,
    *,
    environ: Mapping[str, str] | None = None,
    path: Path | None = None,
) -> Upstream | None:
    """Where the server sends this provider's requests; ``None`` when it holds no key.

    The server's environment wins over ``gateway.toml``. Both are read each
    time, so a key set while the server runs is used by the next request.
    """

    source = os.environ if environ is None else environ
    section = _read_file(path or gateway_config_path()).get(provider.name)
    section = section if isinstance(section, dict) else {}
    key, key_from = (source.get(provider.key_env) or "").strip(), "environment"
    if not key:
        key, key_from = str(section.get("api_key") or "").strip(), "file"
    if not key:
        return None
    base_url = (
        (source.get(provider.url_env) or "").strip()
        or str(section.get("base_url") or "").strip()
        or provider.default_url
    )
    return Upstream(
        provider=provider, base_url=base_url.rstrip("/"), api_key=key, key_from=key_from
    )


def configured_providers(
    *, environ: Mapping[str, str] | None = None, path: Path | None = None
) -> list[str]:
    """The providers the server holds a key for."""

    return [
        name
        for name, provider in PROVIDERS.items()
        if upstream_of(provider, environ=environ, path=path) is not None
    ]


def _write_file(data: dict[str, Any], path: Path) -> None:
    document = tomlkit.document()
    document.add(
        tomlkit.comment("Written by `foreman gateway set-key`. It holds a secret: keep it 0600.")
    )
    for name, section in data.items():
        table = tomlkit.table()
        for key, value in section.items():
            table[key] = value
        document[name] = table
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(tomlkit.dumps(document))
        os.replace(temporary, path)
    except OSError as exc:
        raise GatewayError(f"The gateway's file {path} cannot be written: {exc}") from exc
    finally:
        if temporary.exists():
            temporary.unlink()


def set_provider_key(
    provider: Provider, api_key: str, *, base_url: str | None = None, path: Path | None = None
) -> Path:
    """Keep a provider's key in ``gateway.toml``, for this user alone."""

    key = (api_key or "").strip()
    if not key:
        raise GatewayError("A key is needed.")
    path = path or gateway_config_path()
    data = {
        name: dict(section)
        for name, section in _read_file(path).items()
        if isinstance(section, dict)
    }
    section: dict[str, Any] = {"api_key": key}
    address = (base_url or "").strip().rstrip("/")
    if address:
        if not address.startswith(("https://", "http://")):
            raise GatewayError("The address starts with https:// (or http://).")
        section["base_url"] = address
    data[provider.name] = section
    _write_file(data, path)
    return path


def remove_provider_key(provider: Provider, *, path: Path | None = None) -> bool:
    """Forget a provider's key. False when the file held none."""

    path = path or gateway_config_path()
    data = {
        name: dict(section)
        for name, section in _read_file(path).items()
        if isinstance(section, dict)
    }
    if provider.name not in data:
        return False
    del data[provider.name]
    if data:
        _write_file(data, path)
    else:
        path.unlink(missing_ok=True)
    return True


# What a harness is started with ----------------------------------------------

#: Variables that hold a model's key or sign-in. The server never sends one
#: to a worker, whatever a role's ``[agent.env]`` names.
MODEL_KEY_ENV_NAMES: frozenset[str] = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "GEMINI_API_KEY",
        "AWS_BEARER_TOKEN_BEDROCK",
    }
)

#: Host variables a harness that uses the gateway is not started with: the
#: machine's own keys, addresses and provider switches for this API, which
#: would send the agent somewhere else than the gateway.
WITHHELD_HOST_PREFIXES: dict[str, tuple[str, ...]] = {
    ANTHROPIC.name: ("ANTHROPIC_", "CLAUDE_CODE_OAUTH", "CLAUDE_CODE_USE_"),
}


def without_model_keys(env: Mapping[str, str]) -> dict[str, str]:
    """A step's environment as it is sent to a worker: no model key in it."""

    return {name: value for name, value in env.items() if name not in MODEL_KEY_ENV_NAMES}


def gateway_path(provider: Provider) -> str:
    """The relay's path for a provider, below the server's API prefix."""

    return f"/gateway/{provider.name}"


def harness_environment(provider: Provider, *, base_url: str, token: str) -> dict[str, str]:
    """What a harness is started with to reach its model through the gateway."""

    if provider.name == ANTHROPIC.name:
        return {
            "ANTHROPIC_BASE_URL": base_url,
            # Sent as `Authorization: Bearer`; it comes before any sign-in
            # the machine has saved.
            "ANTHROPIC_AUTH_TOKEN": token,
            # Nothing but model requests: the rest would go around the gateway.
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }
    return {}


# Counting tokens ---------------------------------------------------------------

USAGE_FIELDS: tuple[str, ...] = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)


@dataclass(slots=True)
class ModelUsage:
    """The tokens of one answer, as the model's API reported them."""

    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def take(self, usage: object) -> None:
        """Take the counts an event carries. Each is a running total, so it replaces."""

        if not isinstance(usage, dict):
            return
        for name in USAGE_FIELDS:
            value = usage.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                setattr(self, name, value)


class UsageMeter:
    """Reads the tokens out of an answer while it passes through.

    It is fed the bytes as they are relayed and changes none. A stream
    (server-sent events) is read line by line: ``message_start`` carries the
    model and the input's counts, each ``message_delta`` the running totals.
    Any other answer is JSON with a ``usage`` object. An answer that is
    neither, or was cut short, counts for what was read of it.
    """

    def __init__(self, content_type: str) -> None:
        self._stream = "text/event-stream" in (content_type or "").lower()
        self._buffer = bytearray()
        self._usage = ModelUsage()
        self._seen = False
        self._overflow = False

    def feed(self, chunk: bytes) -> None:
        if self._overflow:
            return
        self._buffer.extend(chunk)
        if self._stream:
            while True:
                end = self._buffer.find(b"\n")
                if end < 0:
                    break
                line = bytes(self._buffer[:end])
                del self._buffer[: end + 1]
                self._line(line)
            if len(self._buffer) > MAX_METERED_BYTES:
                # One line this long is not an event of the API.
                self._buffer.clear()
                self._overflow = True
        elif len(self._buffer) > MAX_METERED_BYTES:
            self._buffer.clear()
            self._overflow = True

    def _line(self, line: bytes) -> None:
        line = line.strip()
        if not line.startswith(b"data:"):
            return
        try:
            event = json.loads(line[5:])
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        if event.get("type") == "message_start":
            message = event.get("message")
            if isinstance(message, dict):
                self._usage.model = str(message.get("model") or "")
                self._usage.take(message.get("usage"))
                self._seen = True
        elif event.get("type") == "message_delta":
            self._usage.take(event.get("usage"))
            self._seen = True

    def close(self) -> ModelUsage | None:
        """The tokens read, or ``None`` when the answer carried none."""

        if self._stream:
            if self._buffer:
                self._line(bytes(self._buffer))
        elif self._buffer and not self._overflow:
            try:
                body = json.loads(bytes(self._buffer))
            except ValueError:
                body = None
            if isinstance(body, dict) and isinstance(body.get("usage"), dict):
                self._usage.model = str(body.get("model") or "")
                self._usage.take(body["usage"])
                self._seen = True
        self._buffer.clear()
        return self._usage if self._seen else None
