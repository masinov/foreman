"""Whether a text holds a secret written out, where a reference should stand.

Foreman records a secret by reference only (``--secret-ref``): a scheme and
where the secret is kept, such as ``env:STAGING_TOKEN``, never its value
(``is_secret_reference``). A free text, such as how to remove a resource, may
name a secret the same way. ``holds_written_secret`` applies the rule to it:
where the text gives a password, a token or a key its value, the value is a
reference, a shell variable or what a command prints, or the text holds a
secret. It also knows the logins of addresses and the shapes of well known
tokens. It cannot tell a secret that nothing in the text says is one.
"""

from __future__ import annotations

import re

#: A reference to a secret: a scheme, a colon, and where it is under that
#: scheme (``env:NAME``, ``file:/path``, ``vault:kv/staging``).
_REFERENCE = re.compile(r"^[a-z][a-z0-9+.-]{0,30}:\S{1,400}$")

#: What is a secret's name and not a place it is kept: ``password:hunter2`` is the secret.
_NOT_A_PLACE = re.compile(r"^(?:password|passwd|passphrase|passcode|pwd|token|api-?key):", re.IGNORECASE)

#: A login in an address: ``scheme://user:value@host``.
_LOGIN = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^\s/:@]*:(?P<value>[^\s/@]+)@")

#: What is read when the command runs, or stands for a value: ``$NAME``,
#: ``${NAME}``, ``%NAME%``, ``$(command)``, a backquoted command, ``<token>``, ``***``.
_NOT_WRITTEN = re.compile(r"^(?:\$\w+|\$\{\w+\}|\$env:\w+|%\w+%|\$\(.*|`.*|<[^<>]*>?|\*+)$", re.IGNORECASE)

#: A name that ends in what a secret is called: ``PGPASSWORD``, ``--api-key``,
#: ``X-Auth-Token``; not ``--secret-id`` or ``--token-file``, which name where one is.
_SECRET_NAME = (
    r"[\w-]*(?:password|passwd|passphrase|passcode|pwd|secret|token|credentials?"
    r"|(?:api|access|private|secret|account|auth)[_-]?key)"
)
#: The value after it: one word, or what stands in quotes.
_VALUE = r"""(?P<value>"[^"]*"|'[^']*'|[^\s"'&;,|)]+)"""

_GIVEN_A_VALUE = (
    # NAME=value, "name": value, Header: value
    re.compile(rf"""(?i)(?<![\w-]){_SECRET_NAME}["']?\s*[:=]\s*{_VALUE}"""),
    # --name value
    re.compile(rf"(?i)(?<!\S)--?{_SECRET_NAME}\s+(?!-){_VALUE}"),
    # Authorization: Bearer value
    re.compile(rf"(?i)\bauthorization[\"']?\s*[:=]\s*(?:(?:bearer|basic|token)\s+)?{_VALUE}"),
    _LOGIN,
    # curl -u user:value
    re.compile(r"""(?i)\bcurl\b[^|;&\n]*?\s(?:-u|--user)[\s=]*["']?[^\s:"']+:(?P<value>[^\s"']+)"""),
)

#: Tokens known by their shape alone, whatever stands before them.
_KNOWN_SHAPE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"sk-[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{16,}"
    r"|xox[abeprs]-[A-Za-z0-9-]{10,}"
    r"|(?:AKIA|ASIA)[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{30,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}"
    r")|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)


def is_secret_reference(text: str) -> bool:
    """Whether ``text`` says where a secret is kept (``env:NAME``), as ``--secret-ref`` takes it.

    ``password:hunter2``, an address with a login in it and a token of a well
    known shape have the form of one and are the secret.
    """

    return bool(
        _REFERENCE.match(text)
        and not _NOT_A_PLACE.match(text)
        and not _LOGIN.match(text)
        and not _KNOWN_SHAPE.search(text)
    )


def _is_written(value: str) -> bool:
    bare = value.strip("\"'").strip()
    # A header's scheme inside the quotes: "Bearer $TOKEN".
    bare = re.sub(r"(?i)^(?:bearer|basic|token)\s+", "", bare)
    return bool(bare) and not is_secret_reference(bare) and not _NOT_WRITTEN.match(bare)


def holds_written_secret(text: str) -> bool:
    """Whether ``text`` gives a secret's value instead of a reference to it, as far as can be told."""

    if _KNOWN_SHAPE.search(text):
        return True
    return any(
        _is_written(match.group("value")) for pattern in _GIVEN_A_VALUE for match in pattern.finditer(text)
    )
