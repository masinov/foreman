"""Whether a text holds a secret written out, where a reference should stand.

Foreman records a secret by reference only (``--secret-ref``): a scheme and
where the secret is kept, such as ``env:STAGING_TOKEN``, never its value
(``is_secret_reference``). A free text, such as how to remove a resource, may
name a secret the same way. ``written_secret`` applies the rule to it:
where the text gives a password, a token or a key its value, the value is a
reference, a shell variable or what a command prints, or the text holds a
secret. It also knows the logins of addresses and the shapes of well known
tokens. It is a help, not a wall: what it cannot tell is in
``docs/guide/resources.md``.
"""

from __future__ import annotations

import re

#: A reference to a secret: a scheme, a colon, and where it is under that
#: scheme (``env:NAME``, ``file:/path``, ``vault:kv/staging``).
_REFERENCE = re.compile(r"^[a-z][a-z0-9+.-]{0,30}:\S{1,400}$")

#: What is a secret's name and not a place it is kept: ``password:hunter2`` is the secret.
#: ``pass:`` is a place, the password store of that name.
_NOT_A_PLACE = re.compile(
    r"^(?:password|passwd|passphrase|passcode|pwd|secret|token|credentials?|api-?key):", re.IGNORECASE
)

#: A login in an address: ``scheme://user:value@host``.
_LOGIN = re.compile(r"(?i)[a-z][a-z0-9+.-]*://[^\s/:@]*:(?P<value>[^\s/@]+)@")

#: What is read when the command runs, or stands for a value: ``$NAME``,
#: ``${NAME}``, ``%NAME%``, ``$(command)``, a backquoted command, ``<token>``, ``***``.
_NOT_WRITTEN = re.compile(r"^(?:\$\w+|\$\{\w+\}|\$env:\w+|%\w+%|\$\(.*|`.*|<[^<>]*>?|\*+)$", re.IGNORECASE)

#: A name that ends in what a secret is called: ``PGPASSWORD``, ``--api-key``,
#: ``X-Auth-Token``, ``DB_PASS``; not ``--secret-id`` or ``--token-file``, which
#: name where one is, nor ``bypass``.
_SECRET_NAME = (
    r"[\w-]*(?:password|passwd|passphrase|passcode|pwd|secret|token|credentials?|(?<![^\W_])pass"
    r"|(?:api|access|private|secret|account|auth)[_-]?key)"
)
#: The value after it: one word, or what stands in quotes.
_VALUE = r"""(?P<value>"[^"]*"|'[^']*'|[^\s"'&;,|)]+)"""
#: Ordinary words after a name and a colon (``the secret: it is unused``): a word
#: of letters alone and, on the same line, another. ``aBcDeF`` is not such a word.
_WORDS = r"[ \t]+(?-i:(?!(?:\w*[a-z][A-Z]){2}))[^\W\d_]+(?:['’][^\W\d_]+)*[ \t]+[\w(]"

#: Each with the ``word`` before the value, which a refusal may repeat.
_GIVEN_A_VALUE = (
    # NAME=value, "name": value, Header: value
    re.compile(rf"""(?i)(?<![\w-])(?P<word>{_SECRET_NAME})["']?\s*(?:=|:(?!{_WORDS}))\s*{_VALUE}"""),
    # --name value
    re.compile(rf"(?i)(?<!\S)(?P<word>--?{_SECRET_NAME})\s+(?!-){_VALUE}"),
    # Bearer value; not "Bearer tokens are ..."
    re.compile(rf"\b(?P<word>Bearer)\s+(?!(?:tokens?|auth\w*|of)\b){_VALUE}"),
    # Authorization: Basic value
    re.compile(rf"(?i)\b(?P<word>authorization)[\"']?\s*[:=]\s*(?:(?:bearer|basic|token)\s+)?{_VALUE}"),
    _LOGIN,
    # curl -u user:value
    re.compile(
        r"""(?i)\bcurl\b(?:\\\n|[^|;&\n])*?\s(?P<word>-u|--user)[\s=]*["']?[^\s:"']+:(?P<value>[^\s"']+)"""
    ),
    # sshpass -p value: its own option, not the port of the ssh it runs
    re.compile(rf"\bsshpass(?:\s+-\w+)*?\s+(?P<word>-p)\s*{_VALUE}"),
    # mysql -pvalue; with a space after it, -p asks for the password
    re.compile(rf"\b(?:mysql|mariadb)[\w-]*(?:\\\n|[^|;&\n])*?\s(?P<word>-p){_VALUE}"),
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


def written_secret(text: str) -> str | None:
    """Where ``text`` gives a secret's value instead of a reference to it, as far as can be told.

    In words that never repeat the value: they name the word before the first
    one written out. None when there is none.
    """

    if _KNOWN_SHAPE.search(text):
        return "a token of a well known shape"
    found = [
        match
        for pattern in _GIVEN_A_VALUE
        for match in pattern.finditer(text)
        if _is_written(match.group("value"))
    ]
    if not found:
        return None
    # The first value: a later name may be a part of it (``--password my-token=x``).
    first = min(found, key=lambda match: match.start("value"))
    word = first.groupdict().get("word")
    return f"what follows `{word}`" if word else "the login in an address"
