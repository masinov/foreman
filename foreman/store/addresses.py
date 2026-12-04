"""Reading a database's ``postgresql://`` address: what it names, and what of it may be shown.

The password of an address goes nowhere but to the server: whatever is shown,
logged or handed to another process is made here.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable
from urllib.parse import quote, unquote

_POSTGRES_SCHEMES = ("postgresql://", "postgres://")

def is_database_address(text: object) -> bool:
    """Whether ``text`` is a Postgres address (``postgresql://...``)."""

    return isinstance(text, str) and text.strip().lower().startswith(_POSTGRES_SCHEMES)


#: An address anywhere in a text, up to the first space (a quote may be in a password).
_ADDRESS_IN_TEXT = re.compile(r"(?i)\bpostgres(?:ql)?://[^\s<>]+")
#: What may follow an address in a text without being part of it.
_AFTER_ADDRESS = "\"'),.;:]}"
HIDDEN = "***"
#: The options of an address that hold a secret (libpq's own names).
_SECRET_OPTIONS = ("password", "sslpassword")
#: The options a handed-out address never carries: they say who logs in, or to what.
_LOGIN_OPTIONS = ("user", "password", "sslpassword", "dbname", "passfile", "service")


def _libpq_options(address: str) -> dict[str, str] | None:
    """The options of ``address`` as libpq reads them (decoded keys, values and userinfo).

    ``None`` when libpq cannot read it. libpq's own rules decide what is the
    password (``?password=`` beats the userinfo, ``?%70assword=`` is the same
    key, a ``@`` in a value is not a login), not a split by hand.
    """

    from psycopg.conninfo import conninfo_to_dict

    try:
        return {key: str(value) for key, value in conninfo_to_dict(address.strip()).items()}
    except Exception:  # noqa: BLE001 - a malformed address is hidden whole by the callers
        return None


def _read_oddly(options: dict[str, str]) -> bool:
    """Whether libpq read a ``@`` into where a server's name, port or database go.

    That is a password with an unencoded ``#``, ``/``, ``?`` or ``@`` that
    ended the login early: libpq reads it, wrongly, as host, port or database.
    """

    return any("@" in options.get(name, "") for name in ("host", "port", "dbname"))


def _legacy_password(address: str) -> str:
    """The password as a hand split reads it: all up to the last ``@`` is the login."""

    _scheme, separator, rest = address.partition("://")
    at = rest.rfind("@")
    if not separator or at < 0:
        return ""
    return rest[:at].partition(":")[2]


def _query_secrets(address: str) -> list[str]:
    """The values of ``password`` and ``sslpassword`` in the query, keys decoded as libpq decodes them."""

    _head, mark, query = address.partition("?")
    if not mark:
        return []
    found = []
    for pair in query.split("&"):
        key, equals, value = pair.partition("=")
        if equals and unquote(key).lower() in _SECRET_OPTIONS:
            found.append(value)
    return found


def address_secrets(address: str) -> list[str]:
    """The passwords an address holds, as written and decoded, for hiding from a message."""

    address = address.strip()
    options = _libpq_options(address)
    found = [options[name] for name in _SECRET_OPTIONS if options and options.get(name)]
    found += _query_secrets(address)
    found += [unquote(value) for value in found]
    if options is None or _read_oddly(options):
        # libpq cannot read it, or read a login as a host: the password is
        # then taken as a hand split takes it, all up to the last ``@``.
        legacy = _legacy_password(address)
        if legacy:
            found += [legacy, unquote(legacy)]
            # Each piece of a password that holds an ``@``: libpq may read the
            # first ``@`` as the end of the login and the rest as the host.
            found += [piece for piece in legacy.split("@") if piece]
    # Written in the address as it is, encoded.
    found += [quote(value, safe="") for value in list(found)]
    return sorted({value for value in found if value}, key=len, reverse=True)


def _authority(host: str, port: str) -> tuple[str, list[tuple[str, str]]]:
    """The ``host:port`` part of an address, and the options for what it cannot hold."""

    hosts = [h for h in host.split(",") if h]
    ports = [p for p in port.split(",") if p]
    if hosts and not any(h.startswith("/") for h in hosts):
        names = [f"[{h}]" if ":" in h else h for h in hosts]
        if len(ports) == len(hosts):
            names = [f"{n}:{p}" for n, p in zip(names, ports)]
        elif ports:
            return ",".join(names), [("port", port)]
        return ",".join(names), []
    extra = [("host", host)] if host else []
    return "", extra + ([("port", port)] if port else [])


def _address_from_options(scheme: str, options: dict[str, str]) -> str:
    """A ``postgresql://`` address written from options, as given."""

    options = dict(options)
    user = options.pop("user", None)
    password = options.pop("password", None)
    dbname = options.pop("dbname", None)
    authority, extra = _authority(options.pop("host", ""), options.pop("port", ""))
    extra += [(key, HIDDEN if key in _SECRET_OPTIONS else value) for key, value in options.items()]
    login = ""
    if user is not None or password is not None:
        login = quote(user or "", safe="")
        if password is not None:
            login += f":{HIDDEN}"
        login += "@"
    text = f"{scheme}://{login}{authority}"
    if dbname:
        text += "/" + quote(dbname, safe="")
    if extra:
        text += "?" + "&".join(f"{quote(k, safe='')}={quote(v, safe='*/:,')}" for k, v in extra)
    return text


def redacted_address(address: str) -> str:
    """The address with every password hidden, however it is spelled.

    Read by libpq's rules (``?password=`` after an ``@``, an encoded key,
    ``sslpassword``). What libpq cannot read is hidden whole, never shown.
    """

    address = address.strip()
    scheme, separator, _rest = address.partition("://")
    if not separator:
        return address
    options = _libpq_options(address)
    if options is None:
        return f"{scheme}://{HIDDEN}"
    shown = _address_from_options(scheme, options)
    # A secret the hand reading finds and libpq does not (an unencoded ``#``
    # or ``/`` in a password): over-hidden rather than shown.
    if _read_oddly(options):
        for secret in address_secrets(address):
            if secret != HIDDEN:
                shown = shown.replace(secret, HIDDEN)
    return shown


def handed_out_address(address: str, user: str, password: str, *, database: str | None = None) -> str:
    """``address`` with its own login and database replaced, its other options kept.

    Built from the parsed options: the user, password, passfile, service and
    (when ``database`` is given) database of the live address are dropped, so
    none of them overrides the login handed out.
    """

    options = _libpq_options(address)
    if options is None:
        raise ValueError("the database address cannot be read")
    kept = {k: v for k, v in options.items() if k not in _LOGIN_OPTIONS}
    authority, query = _authority(kept.pop("host", ""), kept.pop("port", ""))
    scheme = address.strip().partition("://")[0]
    query += list(kept.items())
    name = database if database is not None else options.get("dbname")
    text = f"{scheme}://{quote(user, safe='')}:{quote(password, safe='')}@{authority}"
    if name:
        text += "/" + quote(name, safe="")
    if query:
        text += "?" + "&".join(f"{quote(k, safe='')}={quote(v, safe='/:,')}" for k, v in query)
    return text


def address_for_database(address: str, database: str) -> str:
    """``address`` as it is, naming ``database`` instead of its own (for a login that sweeps every database)."""

    options = _libpq_options(address)
    if options is None:
        raise ValueError("the database address cannot be read")
    options["dbname"] = database
    scheme = address.strip().partition("://")[0]
    authority, query = _authority(options.pop("host", ""), options.pop("port", ""))
    user, password, name = options.pop("user", None), options.pop("password", None), options.pop("dbname")
    query += list(options.items())
    login = ""
    if user is not None or password is not None:
        login = quote(user or "", safe="")
        if password is not None:
            login += ":" + quote(password, safe="")
        login += "@"
    text = f"{scheme}://{login}{authority}/{quote(name, safe='')}"
    if query:
        text += "?" + "&".join(f"{quote(k, safe='')}={quote(v, safe='/:,')}" for k, v in query)
    return text


def scrub_secrets(text: str, addresses: Iterable[str | None]) -> str:
    """``text`` with the passwords of ``addresses`` hidden, and any address in it redacted.

    A driver's error may quote what it was given (``invalid percent-encoded
    token: ...``); nothing it says is shown before this has seen it.
    """

    for address in addresses:
        if address:
            for secret in address_secrets(address):
                text = text.replace(secret, HIDDEN)
    return redact_text(text)


def _redact_match(match: "re.Match[str]") -> str:
    found = match.group(0)
    core = found.rstrip(_AFTER_ADDRESS)
    return redacted_address(core) + found[len(core) :]


def redact_text(text: str) -> str:
    """``text`` with every ``postgresql://`` address in it redacted."""

    return _ADDRESS_IN_TEXT.sub(_redact_match, text)


def database_display(text: str) -> str:
    """Where a database is, to show a person: an address redacted (a path, absolute, where one is still named)."""

    if is_database_address(text):
        return redacted_address(text)
    return os.path.abspath(text)


def database_location(text: str) -> "Path | str":
    """What ``text`` names for a store to open: an address as it is, a path resolved.

    The one place outside the seam's own code that reads an address: a caller
    resolving ``--db`` or an environment variable hands the text here and
    passes on what comes back, without asking which engine it is.
    """

    if is_database_address(text):
        return text.strip()
    return Path(text).expanduser().resolve()


def database_handoff(location: str, environment_name: str) -> tuple[str | None, dict[str, str]]:
    """How to give the database ``location`` to a process this one starts.

    ``(argument, environment)``: a file's path goes as an argument; an address
    holds the server's password, which an argument would show in ``ps``, so it
    goes in the environment under ``environment_name`` and the argument is
    ``None``.
    """

    if is_database_address(location):
        return None, {environment_name: location.strip()}
    return location, {}


def database_folder(location: str) -> Path | None:
    """The folder a database file is in, or ``None`` for a database that is not a file."""

    if is_database_address(location):
        return None
    return Path(location).parent
