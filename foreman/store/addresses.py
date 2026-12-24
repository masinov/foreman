"""Reading a database's ``postgresql://`` address: what it names, and what of it may be shown.

The password of an address goes nowhere but to the server: whatever is shown,
logged or handed to another process is made here.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
from typing import Iterable
from urllib.parse import quote, unquote

from ..domain.errors import ForemanError

_POSTGRES_SCHEMES = ("postgresql://", "postgres://")


class NotADatabaseAddressError(ForemanError):
    """Raised when something other than a ``postgresql://`` address is given for a database."""


def is_database_address(text: object) -> bool:
    """Whether ``text`` is a Postgres address (``postgresql://...``)."""

    return isinstance(text, str) and text.strip().lower().startswith(_POSTGRES_SCHEMES)


def require_database_address(text: object) -> str:
    """Return ``text`` stripped if it is a ``postgresql://`` address, else refuse."""

    raw = str(text)
    if not is_database_address(raw):
        raise NotADatabaseAddressError(
            f"Foreman's database is Postgres, and {raw!r} is not a postgresql:// address. "
            "A new install sets its database up with `foreman db setup --container` (or "
            "`--existing`); an install whose database is a SQLite file (`.foreman.db`) moves it "
            "with `foreman db migrate-to-postgres`."
        )
    return raw.strip()


#: How an address starts in a text: with the driver another tool's address names
#: (``postgresql+psycopg://``), and with the slashes as a JSON encoder may write
#: them (``postgresql:\/\/``, more backslashes when it is encoded again).
_SCHEME_IN_TEXT = r"postgres(?:ql)?(?:\+[\w.-]+)?:(?:\\*/){2}"
#: An address anywhere in a text, up to the first space (a quote may be in a password)
#: or the next address. Whatever stands before it, a letter too: in a text that holds
#: encoded JSON a line break is written ``\n``, so the address reads ``npostgresql://``.
#: Two addresses with only such an escape or a comma between them are two, or the
#: second one's password would be read as a part of the first one's database. An address
#: directly in the value of a password option is a part of that password.
_ADDRESS_IN_TEXT = re.compile(
    rf"(?i){_SCHEME_IN_TEXT}"
    rf"""(?:[?&](?:ssl)?password=[^\s<>&,"'\\]*|(?!{_SCHEME_IN_TEXT})[^\s<>])+"""
)
#: The scheme, the driver, the slashes and the rest of an address found in a text.
_ADDRESS_PARTS = re.compile(r"(?is)(postgres(?:ql)?)(\+[\w.-]+)?:\\*/(\\*)/(.*)")
#: What may follow an address in a text without being part of it.
_AFTER_ADDRESS = "\"'),.;:]}"
#: One string of an encoded JSON document, with its quotes. Nothing else in one holds a quote.
_JSON_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')
HIDDEN = "***"
#: The options of an address that hold a secret (libpq's own names).
_SECRET_OPTIONS = ("password", "sslpassword")
#: A password option read as a part of the user: with no ``/`` before the ``?``, a ``@``
#: in the option's value ends the login (``postgresql://h?password=a@b``).
_OPTION_IN_USER = re.compile(r"(?i)[?&](?:ssl)?password=")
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

    address = require_database_address(address)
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


def _server_of(options: dict[str, str]) -> tuple[str, str, str]:
    return options.get("host", ""), options.get("hostaddr", ""), options.get("port") or "5432"


def on_same_server(address: str, other: str) -> bool:
    """Whether both addresses name the same server, written the same way.

    What is not a ``postgresql://`` address, cannot be read, names no host, or
    leaves the server to a service file is on no server that can be told, so it
    is never the same.
    """

    if not (is_database_address(address) and is_database_address(other)):
        return False
    first, second = _libpq_options(address), _libpq_options(other)
    if first is None or second is None or "service" in first or "service" in second:
        return False
    server = _server_of(first)
    return bool(server[0] or server[1]) and server == _server_of(second)


#: A server on this machine at its usual place: the loopback, or a system's socket directory.
_THIS_MACHINE = "localhost"
#: Where the packaged servers put their socket, and libpq looks when no host is named.
_SYSTEM_SOCKET_DIRECTORIES = ("/tmp", "/run/postgresql", "/var/run/postgresql")


def _place(host: str) -> str:
    """One spelling for a host of an address: a name, an IP address or a socket's directory."""

    if not host:
        return _THIS_MACHINE
    if host.startswith("/"):
        directory = os.path.realpath(host)
        system = {os.path.realpath(name) for name in _SYSTEM_SOCKET_DIRECTORIES}
        return _THIS_MACHINE if directory in system else directory
    name = host.lower().rstrip(".")
    try:
        number = ipaddress.ip_address(name)
    except ValueError:
        return name
    return _THIS_MACHINE if number.is_loopback or number.is_unspecified else str(number)


def _port(port: str) -> str:
    """One spelling for a port: the usual one when none is given, and no leading zeros, as libpq reads it."""

    port = port.strip()
    return str(int(port)) if port.isdecimal() else port or "5432"


def _places(address: str) -> set[tuple[str, str]] | None:
    """Every place (host and port) ``address`` may connect to, or ``None`` when it cannot be told.

    A host with a ``hostaddr`` is two places: libpq connects to the number, and
    the name still says which server is meant.
    """

    options = _libpq_options(address) if is_database_address(address) else None
    if options is None or "service" in options:
        return None
    hosts, numbers, ports = (options.get(name, "").split(",") for name in ("host", "hostaddr", "port"))
    count = max(len(hosts), len(numbers))
    # What is left out, and one port for several hosts, is the same for each.
    hosts, numbers = (names * count if names == [""] else names for names in (hosts, numbers))
    ports = ports * count if len(ports) == 1 else ports
    if not len(hosts) == len(numbers) == len(ports):
        return None  # libpq refuses lists that do not pair up.
    return {
        (_place(name), _port(port))
        for host, number, port in zip(hosts, numbers, ports)
        # With neither, the server is this machine's.
        for name in ({host.strip(), number.strip()} - {""} or {""})
    }


def may_be_on_same_server(address: str, other: str) -> bool:
    """Whether the two addresses may name one server: for a refusal, where doubt counts as yes.

    ``on_same_server`` asks for the same spelling and is for a permission. Here
    the loopback's names, a socket directory's paths, any one of several hosts,
    and both the ``host`` and the ``hostaddr`` of each count, and so does an
    address that does not say its server. No name is looked up: two DNS names
    of one server are not seen to be one.
    """

    first, second = _places(address), _places(other)
    return first is None or second is None or bool(first & second)


def redacted_address(address: str) -> str:
    """The address with every password hidden, however it is spelled.

    Read by libpq's rules (``?password=`` after an ``@``, an encoded key,
    ``sslpassword``). What libpq cannot read is hidden whole, never shown.
    """

    address = require_database_address(address)
    scheme, _separator, _rest = address.partition("://")
    options = _libpq_options(address)
    if options is None or _OPTION_IN_USER.search(options.get("user", "")):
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

    address = require_database_address(address)
    options = _libpq_options(address)
    if options is None:
        raise ValueError("the database address cannot be read")
    kept = {k: v for k, v in options.items() if k not in _LOGIN_OPTIONS}
    authority, query = _authority(kept.pop("host", ""), kept.pop("port", ""))
    scheme = address.partition("://")[0]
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

    address = require_database_address(address)
    options = _libpq_options(address)
    if options is None:
        raise ValueError("the database address cannot be read")
    options["dbname"] = database
    scheme = address.partition("://")[0]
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
        if address and is_database_address(address):
            for secret in address_secrets(address):
                text = text.replace(secret, HIDDEN)
    return redact_text(text)


def _options_of_another(address: str) -> int:
    """Where a password option starts that ``address`` has no ``?`` for, or -1.

    ``x&password=...`` is what is left of an address whose own option holds
    this one (``?application_name=postgres://x&password=...``): libpq would
    read it, alone, as a host or a database.
    """

    for option in re.finditer(r"&([^=&]*)=", address.partition("?")[0]):
        if unquote(option.group(1)).lower() in _SECRET_OPTIONS:
            return option.start()
    return -1


def _redacted_in_text(address: str) -> str:
    """``redacted_address`` for an address found in a text, with what an address around it left behind."""

    end = _options_of_another(address)
    if end < 0:
        return redacted_address(address)
    options = address[end:]
    if "@" in options:
        # The ``&`` may as well be in this address's own login: nothing of it is shown.
        return f"{address.partition('://')[0]}://{HIDDEN}"
    pairs = []
    for pair in options.split("&"):
        key, equals, _value = pair.partition("=")
        pairs.append(f"{key}={HIDDEN}" if equals and unquote(key).lower() in _SECRET_OPTIONS else pair)
    return redacted_address(address[:end]) + "&".join(pairs)


def _redact_match(match: "re.Match[str]") -> str:
    found = match.group(0)
    core = found.rstrip(_AFTER_ADDRESS)
    parts = _ADDRESS_PARTS.fullmatch(core)
    if parts is None:  # pragma: no cover - what is matched starts with a scheme
        return HIDDEN
    scheme, driver, escape, rest = parts.groups()
    if escape:
        rest = re.sub(r"\\+/", "/", rest)
    # Read as libpq's own spelling, and shown in the one it was found in.
    shown = _redacted_in_text(f"{scheme}://{rest}").partition("://")[2]
    if escape:
        shown = shown.replace("/", f"{escape}/")
    return f"{scheme}{driver or ''}:{escape}/{escape}/{shown}{found[len(core) :]}"


def redact_text(text: str) -> str:
    """``text`` with every database address in it redacted, in whatever spelling it stands there."""

    return _ADDRESS_IN_TEXT.sub(_redact_match, text)


def redact_json(document: str) -> str:
    """``document``, an encoded JSON text, with the addresses in its strings redacted.

    Each string (a key too) is redacted as it reads and encoded again, so the
    document stays valid. ``redact_text`` over the encoded text would take a
    part of an escape (``\\"``) into an address.
    """

    return _JSON_STRING.sub(_redact_json_string, document)


def _redact_json_string(match: "re.Match[str]") -> str:
    encoded = match.group(0)
    text = json.loads(encoded)
    shown = redact_text(text)
    return encoded if shown == text else json.dumps(shown)


def database_display(address: str) -> str:
    """Where a database is, to show a person: its address with every password hidden."""

    return redacted_address(address)


def database_handoff(address: str, environment_name: str) -> dict[str, str]:
    """How to give the database ``address`` to a process this one starts.

    An address holds the server's password, which an argument would show in
    ``ps``, so it always goes in the environment under ``environment_name``.
    """

    return {environment_name: require_database_address(address)}
