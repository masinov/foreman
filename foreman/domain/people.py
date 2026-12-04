"""People of a Foreman server, their sessions and one-time links (ADR-0050).

A person signs in with a login and a password (ADR-0047 section 3). Foreman
keeps the password as an Argon2 hash and never the secret of a session or a
link: :func:`mint_secret` makes one, the caller hands it over once, and only
:func:`hash_secret` output reaches the database.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .errors import ForemanError
from .models import utc_now_text

#: How long a session lasts after it was last used.
SESSION_LIFETIME = timedelta(days=30)
#: A session's last use is written again only when it is older than this.
SESSION_TOUCH_INTERVAL = timedelta(minutes=5)
#: How long a one-time link can set a password.
PASSWORD_LINK_LIFETIME = timedelta(hours=72)

#: The shortest password. Length is the one rule (NIST SP 800-63B).
MIN_PASSWORD_LENGTH = 10
#: Argon2's input is bounded so a request cannot make hashing arbitrarily long.
MAX_PASSWORD_LENGTH = 256

#: After this many wrong passwords in a row, sign-in for the login waits.
MAX_FAILED_SIGN_INS = 10
#: How long it waits, from the last wrong password.
SIGN_IN_LOCK = timedelta(minutes=15)

#: How a token of a person starts, so it is told from a project's (``fmn_``).
PERSONAL_TOKEN_PREFIX = "fmp_"
#: A token a script uses, made by its person, with an expiry they choose.
TOKEN_KIND_PERSONAL = "personal"
#: A token the command line got by signing in with a device code.
TOKEN_KIND_CLI = "cli"
TOKEN_KINDS: tuple[str, ...] = (TOKEN_KIND_PERSONAL, TOKEN_KIND_CLI)
#: A script's token lasts this long unless its person says otherwise, and never longer than the second.
PERSONAL_TOKEN_DEFAULT_DAYS = 90
PERSONAL_TOKEN_MAX_DAYS = 365
#: The command line's sign-in lasts as a session does, from its last use.
CLI_TOKEN_LIFETIME = SESSION_LIFETIME

#: How long a device code can be approved, and how often the command line asks.
DEVICE_CODE_LIFETIME = timedelta(minutes=10)
DEVICE_POLL_SECONDS = 3
#: At most this many device codes wait for approval at once: asking for one needs no sign-in.
MAX_PENDING_DEVICE_CODES = 50
# No vowels (no words), and none of the letters and digits mistaken for each other.
_USER_CODE_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"

_LOGIN = re.compile(r"^[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?$")
_SECRET_BYTES = 32

_HASHER = PasswordHasher()
#: Verified when a login does not exist, so a wrong login takes as long as a
#: wrong password.
_ABSENT_HASH = _HASHER.hash(secrets.token_urlsafe(_SECRET_BYTES))


class PeopleError(ForemanError):
    """A login, a name or a password that is not acceptable. The message says why."""


@dataclass(slots=True)
class Person:
    """A person of the server. Disabled, never deleted (ADR-0050 section 1)."""

    id: str
    login: str
    name: str
    password_hash: str = ""
    is_administrator: bool = False
    disabled_at: str | None = None
    created_by: str = ""
    created_at: str = field(default_factory=utc_now_text)
    failed_sign_ins: int = 0
    last_failed_sign_in_at: str | None = None

    @property
    def is_disabled(self) -> bool:
        return self.disabled_at is not None

    @property
    def has_password(self) -> bool:
        return bool(self.password_hash)


@dataclass(slots=True)
class Session:
    """A signed-in browser. ``token_hash`` is the SHA-256 of the cookie's value."""

    id: str
    person_id: str
    token_hash: str
    expires_at: str
    created_at: str = field(default_factory=utc_now_text)
    last_seen_at: str = field(default_factory=utc_now_text)
    ended_at: str | None = None


@dataclass(slots=True)
class PasswordLink:
    """A one-time link that sets a person's password."""

    id: str
    person_id: str
    token_hash: str
    expires_at: str
    created_by: str = ""
    created_at: str = field(default_factory=utc_now_text)
    used_at: str | None = None


#: What a person is in a project (ADR-0050 section 2).
PROJECT_ROLES: tuple[str, ...] = ("owner", "member")


@dataclass(slots=True)
class ProjectMember:
    """A person of a project, as its owner or its member (ADR-0050 section 2)."""

    project_id: str
    person_id: str
    role: str = "member"
    added_by: str = ""
    added_at: str = field(default_factory=utc_now_text)

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"


@dataclass(slots=True)
class PersonalToken:
    """A person's token: a script's, or the command line's sign-in.

    ``token_hash`` is the SHA-256 of the secret, which is shown once.
    """

    id: str
    person_id: str
    name: str
    token_hash: str
    expires_at: str
    kind: str = TOKEN_KIND_PERSONAL
    created_at: str = field(default_factory=utc_now_text)
    last_used_at: str | None = None
    revoked_at: str | None = None


@dataclass(slots=True)
class DeviceCode:
    """A sign-in the command line started and a person approves in a browser (RFC 8628)."""

    id: str
    device_code_hash: str
    user_code: str
    expires_at: str
    client_name: str = ""
    created_at: str = field(default_factory=utc_now_text)
    approved_by: str | None = None
    decided_at: str | None = None
    denied: bool = False
    consumed_at: str | None = None


def mint_personal_token() -> str:
    """Return one new secret for a person's token."""

    return PERSONAL_TOKEN_PREFIX + secrets.token_urlsafe(_SECRET_BYTES)


def looks_like_personal_token(presented: str | None) -> bool:
    """Whether a presented credential has the shape of a person's token."""

    return bool(presented) and presented.strip().startswith(PERSONAL_TOKEN_PREFIX)


def mint_user_code() -> str:
    """Return the short code a person types to approve a device: ``XXXX-XXXX``."""

    letters = "".join(secrets.choice(_USER_CODE_ALPHABET) for _ in range(8))
    return f"{letters[:4]}-{letters[4:]}"


def clean_user_code(code: str) -> str:
    """A typed code as it is stored: upper case, with its dash."""

    letters = "".join(ch for ch in (code or "").upper() if ch.isalnum())
    return f"{letters[:4]}-{letters[4:]}" if len(letters) == 8 else letters


def clean_token_name(name: str) -> str:
    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise PeopleError("A token needs a name.")
    if len(cleaned) > 80:
        raise PeopleError("A token's name is at most 80 characters.")
    return cleaned


def clean_project_role(role: str) -> str:
    """Return ``role`` when it names one of a project's two roles."""

    cleaned = (role or "").strip().lower()
    if cleaned not in PROJECT_ROLES:
        raise PeopleError("A person is a project's owner or its member.")
    return cleaned


def clean_login(login: str) -> str:
    """Return ``login`` as it is stored: lower case, checked."""

    cleaned = (login or "").strip().lower()
    if not _LOGIN.match(cleaned):
        raise PeopleError(
            "A login is 1 to 64 lower-case letters, digits, dots, dashes or underscores, "
            "starting and ending with a letter or a digit."
        )
    return cleaned


def clean_name(name: str) -> str:
    """Return the name a person is shown by."""

    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise PeopleError("A person needs a name.")
    if len(cleaned) > 120:
        raise PeopleError("A name is at most 120 characters.")
    return cleaned


def check_password(password: str) -> str:
    """Return ``password`` when it may be set; say why when it may not."""

    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise PeopleError(f"A password is at least {MIN_PASSWORD_LENGTH} characters.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PeopleError(f"A password is at most {MAX_PASSWORD_LENGTH} characters.")
    return password


def hash_password(password: str) -> str:
    """Return the Argon2id hash stored for ``password``."""

    return _HASHER.hash(check_password(password))


def password_matches(password_hash: str, password: str) -> bool:
    """Whether ``password`` is the one ``password_hash`` was made from.

    An empty hash (no password set yet) matches nothing, and takes as long.
    """

    if not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
        password = ""
    try:
        matched = _HASHER.verify(password_hash or _ABSENT_HASH, password)
    except (VerificationError, InvalidHashError):
        return False
    return bool(matched) and bool(password_hash)


def password_needs_rehash(password_hash: str) -> bool:
    """Whether the hash was made with older parameters than today's."""

    try:
        return _HASHER.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def mint_secret() -> str:
    """Return one new secret for a session or a link."""

    return secrets.token_urlsafe(_SECRET_BYTES)


def hash_secret(secret: str) -> str:
    """Return the SHA-256 kept in place of a session's or a link's secret."""

    return hashlib.sha256((secret or "").strip().encode("utf-8")).hexdigest()


def instant_text(moment: datetime) -> str:
    """``moment`` as the store writes an instant."""

    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def instant_of(text: str) -> datetime:
    """The instant the store's text names."""

    return datetime.fromisoformat(text.replace("Z", "+00:00"))
