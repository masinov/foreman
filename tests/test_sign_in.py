"""People, the one-time link, sign-in and the session every route needs (ADR-0050)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from foreman.api.app import create_dashboard_app
from foreman.api.sessions import CSRF_HEADER, PLAIN_SESSION_COOKIE, SESSION_COOKIE
from foreman.cli import main
from foreman.domain import people as rules
from foreman.domain.actors import person_actor
from foreman.domain.models import Project
from foreman.mutations import people
from foreman.mutations.base import MutationError
from foreman.store import ForemanStore
from foreman.store.review_copy import TABLES_EMPTIED_IN_A_COPY
from foreman.store.session_login import UNREADABLE_TABLES

BASE = "/api/v1"
PASSWORD = "correct horse battery"
CSRF = {CSRF_HEADER: "1"}


def _add(store: ForemanStore, login: str = "ada", *, administrator: bool = False, password: str | None = PASSWORD):
    issued = people.add_person(
        store, login=login, name=login.title(), administrator=administrator, actor="tests"
    )
    if password is not None:
        people.set_password_with_link(store, issued.secret, password)
    return issued


def _client(database: str) -> TestClient:
    # https, so the client sends the Secure cookie back as a browser does.
    return TestClient(create_dashboard_app(database), base_url="https://testserver")


# --- People -----------------------------------------------------------------


def test_a_person_is_added_with_a_link_and_no_password(store: ForemanStore) -> None:
    issued = people.add_person(store, login="Ada", name="  Ada   Lovelace ", actor="tests")

    person = store.get_person_by_login("ADA")
    assert (person.login, person.name, person.has_password) == ("ada", "Ada Lovelace", False)
    assert issued.secret not in (issued.link.token_hash, "")
    assert issued.link.token_hash == rules.hash_secret(issued.secret)


@pytest.mark.parametrize("login", ["", "a b", "-ada", "ada-", "a" * 65, "ad@a"])
def test_a_login_that_is_not_one_is_refused(store: ForemanStore, login: str) -> None:
    with pytest.raises(MutationError, match="A login is"):
        people.add_person(store, login=login, name="Ada", actor="tests")


def test_a_login_is_taken_whatever_its_case(store: ForemanStore) -> None:
    _add(store, "ada")
    with pytest.raises(MutationError, match="is taken"):
        people.add_person(store, login="ADA", name="Another", actor="tests")
    assert len(store.list_people()) == 1


def test_a_password_is_stored_as_an_argon2_hash(store: ForemanStore) -> None:
    _add(store)
    stored = store.get_person_by_login("ada").password_hash
    assert stored.startswith("$argon2id$") and PASSWORD not in stored


def test_a_short_password_is_refused_and_the_link_still_works(store: ForemanStore) -> None:
    issued = _add(store, password=None)
    with pytest.raises(MutationError, match="at least 10 characters"):
        people.set_password_with_link(store, issued.secret, "short")
    assert people.set_password_with_link(store, issued.secret, PASSWORD).person.login == "ada"


def test_a_link_works_once(store: ForemanStore) -> None:
    issued = _add(store, password=None)
    people.set_password_with_link(store, issued.secret, PASSWORD)
    with pytest.raises(people.LinkRefused):
        people.set_password_with_link(store, issued.secret, "another password")
    assert people.sign_in(store, "ada", PASSWORD).person.login == "ada"


def test_a_link_expires(store: ForemanStore) -> None:
    issued = _add(store, password=None)
    later = datetime.now(timezone.utc) + rules.PASSWORD_LINK_LIFETIME + timedelta(minutes=1)
    with pytest.raises(people.LinkRefused):
        people.set_password_with_link(store, issued.secret, PASSWORD, now=lambda: later)


def test_a_new_link_ends_the_one_before(store: ForemanStore) -> None:
    first = _add(store, password=None)
    second = people.reset_password(store, "ada", actor="tests")
    with pytest.raises(people.LinkRefused):
        people.person_of_link(store, first.secret)
    assert people.person_of_link(store, second.secret).login == "ada"


def test_a_reset_ends_sessions_and_keeps_the_password_until_the_link_is_used(store: ForemanStore) -> None:
    _add(store)
    before = people.sign_in(store, "ada", PASSWORD)
    issued = people.reset_password(store, "ada", actor="tests")

    assert people.person_of_session(store, before.secret) is None
    again = people.sign_in(store, "ada", PASSWORD)
    people.set_password_with_link(store, issued.secret, "a brand new password")
    assert people.person_of_session(store, again.secret) is None
    with pytest.raises(people.SignInRefused):
        people.sign_in(store, "ada", PASSWORD)


# --- Sign-in ----------------------------------------------------------------


def test_sign_in_gives_a_session_whose_secret_is_not_stored(store: ForemanStore) -> None:
    _add(store)
    signed = people.sign_in(store, "Ada", PASSWORD)

    assert people.person_of_session(store, signed.secret).login == "ada"
    assert signed.session.token_hash == rules.hash_secret(signed.secret)
    assert signed.secret != signed.session.token_hash


@pytest.mark.parametrize(
    ("login", "password"), [("ada", "the wrong password"), ("nobody", PASSWORD), ("grace", PASSWORD)]
)
def test_sign_in_refuses_with_one_sentence(store: ForemanStore, login: str, password: str) -> None:
    _add(store, "ada")
    _add(store, "grace", password=None)  # No password set yet.
    with pytest.raises(people.SignInRefused) as refused:
        people.sign_in(store, login, password)
    assert str(refused.value) == people.SIGN_IN_REFUSED


def test_ten_wrong_passwords_lock_the_login_for_a_while(store: ForemanStore) -> None:
    _add(store)
    for _ in range(rules.MAX_FAILED_SIGN_INS):
        with pytest.raises(people.SignInRefused):
            people.sign_in(store, "ada", "the wrong password")

    with pytest.raises(people.SignInRefused, match="Too many wrong passwords"):
        people.sign_in(store, "ada", PASSWORD)
    later = datetime.now(timezone.utc) + rules.SIGN_IN_LOCK + timedelta(minutes=1)
    assert people.sign_in(store, "ada", PASSWORD, now=lambda: later).person.login == "ada"
    assert store.get_person_by_login("ada").failed_sign_ins == 0


def test_a_session_ends_at_sign_out_and_when_it_is_not_used(store: ForemanStore) -> None:
    _add(store)
    first = people.sign_in(store, "ada", PASSWORD)
    second = people.sign_in(store, "ada", PASSWORD)

    people.sign_out(store, first.secret)
    assert people.person_of_session(store, first.secret) is None
    unused = datetime.now(timezone.utc) + rules.SESSION_LIFETIME + timedelta(minutes=1)
    assert people.person_of_session(store, second.secret, now=lambda: unused) is None


def test_using_a_session_keeps_it(store: ForemanStore) -> None:
    _add(store)
    signed = people.sign_in(store, "ada", PASSWORD)
    most = datetime.now(timezone.utc) + rules.SESSION_LIFETIME - timedelta(days=1)
    assert people.person_of_session(store, signed.secret, now=lambda: most) is not None
    past_the_first_expiry = most + timedelta(days=2)
    assert people.person_of_session(store, signed.secret, now=lambda: past_the_first_expiry) is not None


# --- Disabling, and the administrator the server always has ------------------


def test_a_disabled_person_cannot_sign_in_and_their_sessions_end(store: ForemanStore) -> None:
    _add(store, "root", administrator=True)
    _add(store)
    signed = people.sign_in(store, "ada", PASSWORD)

    people.disable_person(store, "ada")
    assert people.person_of_session(store, signed.secret) is None
    with pytest.raises(people.SignInRefused):
        people.sign_in(store, "ada", PASSWORD)
    assert store.get_person_by_login("ada") is not None  # Disabled, never deleted.

    people.enable_person(store, "ada")
    assert people.sign_in(store, "ada", PASSWORD).person.login == "ada"


def test_the_last_administrator_stays(store: ForemanStore) -> None:
    _add(store, "root", administrator=True)
    _add(store, "ada")
    for change in (
        lambda: people.disable_person(store, "root"),
        lambda: people.set_administrator(store, "root", False),
    ):
        with pytest.raises(MutationError, match="only administrator"):
            change()

    people.set_administrator(store, "ada", True)
    people.set_administrator(store, "root", False)
    assert [p.login for p in store.list_people() if p.is_administrator] == ["ada"]


def test_people_are_kept_from_agent_sessions_and_review_copies() -> None:
    for table in ("people", "sessions", "password_links"):
        assert table in UNREADABLE_TABLES
        assert table in TABLES_EMPTIED_IN_A_COPY


# --- The API ----------------------------------------------------------------


@pytest.fixture
def signed_out(database: str) -> TestClient:
    with ForemanStore(database) as store:
        store.initialize()
        store.save_project(Project(id="alpha", name="Alpha", repo_path="/tmp", workflow_id="development"))
        _add(store, "root", administrator=True)
        _add(store, "ada")
    return _client(database)


def _sign_in(client: TestClient, login: str = "ada", password: str = PASSWORD):
    return client.post(f"{BASE}/auth/sign-in", json={"login": login, "password": password}, headers=CSRF)


@pytest.mark.parametrize("path", ["/session", "/projects", "/people", "/machine", "/tokens"])
def test_a_route_without_a_session_answers_401(signed_out: TestClient, path: str) -> None:
    response = signed_out.get(f"{BASE}{path}")
    assert response.status_code == 401
    assert response.json() == {"error": "Sign in to use the dashboard.", "code": "unauthorized"}


def test_signing_in_sets_a_host_only_cookie_no_script_can_read(signed_out: TestClient) -> None:
    response = _sign_in(signed_out)

    assert response.status_code == 200
    assert response.json()["login"] == "ada" and response.json()["authentication"] == "account"
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{SESSION_COOKIE}=")
    for attribute in ("HttpOnly", "Secure", "Path=/", "SameSite=lax"):
        assert attribute in cookie
    assert "Domain" not in cookie
    assert signed_out.get(f"{BASE}/session").json()["name"] == "Ada"
    assert signed_out.get(f"{BASE}/projects").status_code == 200


@pytest.mark.parametrize("host", ["localhost:8080", "127.0.0.1:8080"])
def test_over_plain_http_on_this_machine_the_cookie_has_no_prefix_a_browser_would_refuse(
    database: str, host: str
) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _add(store)
    client = TestClient(create_dashboard_app(database), base_url=f"http://{host}")

    cookie = _sign_in(client).headers["set-cookie"]
    assert cookie.startswith(f"{PLAIN_SESSION_COOKIE}=") and "HttpOnly" in cookie
    assert "Secure" not in cookie
    assert client.get(f"{BASE}/session").json()["login"] == "ada"
    cleared = client.post(f"{BASE}/auth/sign-out", headers=CSRF).headers.get_list("set-cookie")
    assert any(value.startswith(f"{PLAIN_SESSION_COOKIE}=") for value in cleared)
    assert client.get(f"{BASE}/session").status_code == 401


def test_over_plain_http_to_another_host_only_the_secure_cookie_is_set_or_read(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        _add(store)
        secret = people.sign_in(store, "ada", PASSWORD).secret
    client = TestClient(create_dashboard_app(database), base_url="http://foreman.example")

    assert _sign_in(client).headers["set-cookie"].startswith(f"{SESSION_COOKIE}=")
    plain = client.get(f"{BASE}/session", headers={"Cookie": f"{PLAIN_SESSION_COOKIE}={secret}"})
    assert plain.status_code == 401


def _plain_http_client(database: str, base_url: str, hosts: tuple[str, ...]) -> TestClient:
    with ForemanStore(database) as store:
        store.initialize()
        _add(store)
    return TestClient(create_dashboard_app(database, plain_http_hosts=hosts), base_url=base_url)


@pytest.mark.parametrize(
    ("base_url", "hosts"),
    [
        ("http://10.20.30.40:8080", ("10.20.30.40",)),
        ("http://foreman.lan", ("FOREMAN.lan:8080",)),
        ("http://foreman.lan:8080", ("10.20.30.40, foreman.lan",)),
    ],
)
def test_at_a_named_plain_http_host_the_cookie_has_no_prefix_and_signs_in(
    database: str, base_url: str, hosts: tuple[str, ...]
) -> None:
    client = _plain_http_client(database, base_url, hosts)

    cookie = _sign_in(client).headers["set-cookie"]
    assert cookie.startswith(f"{PLAIN_SESSION_COOKIE}=") and "HttpOnly" in cookie
    assert "Secure" not in cookie and "Domain" not in cookie
    assert client.get(f"{BASE}/session").json()["login"] == "ada"
    assert client.get(f"{BASE}/projects").status_code == 200
    cleared = client.post(f"{BASE}/auth/sign-out", headers=CSRF).headers.get_list("set-cookie")
    assert any(value.startswith(f"{PLAIN_SESSION_COOKIE}=") for value in cleared)
    assert client.get(f"{BASE}/session").status_code == 401


def test_over_https_at_a_named_plain_http_host_the_cookie_is_still_the_secure_one(database: str) -> None:
    client = _plain_http_client(database, "https://10.20.30.40:8443", ("10.20.30.40",))

    cookie = _sign_in(client).headers["set-cookie"]
    assert cookie.startswith(f"{SESSION_COOKIE}=") and "Secure" in cookie
    assert client.get(f"{BASE}/session").json()["login"] == "ada"
    # Over HTTPS the plain cookie is never read, even at a named host.
    secret = client.cookies[SESSION_COOKIE]
    client.cookies.clear()
    plain = client.get(f"{BASE}/session", headers={"Cookie": f"{PLAIN_SESSION_COOKIE}={secret}"})
    assert plain.status_code == 401


def test_a_host_that_is_not_named_still_needs_https(database: str) -> None:
    client = _plain_http_client(database, "http://10.20.30.41:8080", ("10.20.30.40",))
    with ForemanStore(database) as store:
        secret = people.sign_in(store, "ada", PASSWORD).secret

    assert _sign_in(client).headers["set-cookie"].startswith(f"{SESSION_COOKIE}=")
    plain = client.get(f"{BASE}/session", headers={"Cookie": f"{PLAIN_SESSION_COOKIE}={secret}"})
    assert plain.status_code == 401


@pytest.mark.parametrize("value", ["http://10.20.30.40", "*.lan", "10.20.30.0/24", "0.0.0.0", "ada@foreman.lan"])
def test_a_plain_http_host_that_is_not_a_host_name_is_refused(database: str, value: str) -> None:
    with pytest.raises(ValueError, match="plain-http host"):
        create_dashboard_app(database, plain_http_hosts=(value,))


def test_the_reload_factory_reads_the_plain_http_hosts_from_the_environment(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from foreman.api.app import create_dashboard_app_from_env
    from foreman.api.sessions import PLAIN_HTTP_HOSTS_VARIABLE

    with ForemanStore(database) as store:
        store.initialize()
        _add(store)
    monkeypatch.setenv("FOREMAN_DASHBOARD_DB_PATH", database)
    monkeypatch.setenv(PLAIN_HTTP_HOSTS_VARIABLE, "foreman.lan,10.20.30.40")
    client = TestClient(create_dashboard_app_from_env(), base_url="http://foreman.lan")

    assert _sign_in(client).headers["set-cookie"].startswith(f"{PLAIN_SESSION_COOKIE}=")
    assert client.get(f"{BASE}/session").json()["login"] == "ada"


def test_a_wrong_password_answers_401_and_sets_no_cookie(signed_out: TestClient) -> None:
    response = _sign_in(signed_out, password="the wrong password")
    assert response.status_code == 401
    assert response.json()["error"] == people.SIGN_IN_REFUSED
    assert "set-cookie" not in response.headers


def test_a_change_without_the_csrf_header_is_refused_signed_in_or_not(signed_out: TestClient) -> None:
    body = {"login": "ada", "password": PASSWORD}
    assert signed_out.post(f"{BASE}/auth/sign-in", json=body).status_code == 403
    _sign_in(signed_out)
    assert signed_out.post(f"{BASE}/auth/sign-out").status_code == 403
    assert signed_out.get(f"{BASE}/session").status_code == 200


def test_signing_out_ends_the_session_on_the_server(signed_out: TestClient) -> None:
    secret = _sign_in(signed_out).cookies[SESSION_COOKIE]
    assert signed_out.post(f"{BASE}/auth/sign-out", headers=CSRF).json() == {"signed_out": True}

    assert signed_out.get(f"{BASE}/session").status_code == 401
    # The cookie's old value is no way back in.
    replay = signed_out.get(f"{BASE}/session", headers={"Cookie": f"{SESSION_COOKIE}={secret}"})
    assert replay.status_code == 401


def test_the_link_page_says_who_it_is_for_and_setting_the_password_signs_in(database: str) -> None:
    with ForemanStore(database) as store:
        store.initialize()
        issued = _add(store, "grace", password=None)
    client = _client(database)

    assert client.get(f"{BASE}/auth/password-links/{issued.secret}").json() == {
        "login": "grace", "name": "Grace", "has_password": False,
    }
    short = client.post(f"{BASE}/auth/password-links/{issued.secret}", json={"password": "short"}, headers=CSRF)
    assert (short.status_code, short.json()["field"]) == (400, "password")
    done = client.post(f"{BASE}/auth/password-links/{issued.secret}", json={"password": PASSWORD}, headers=CSRF)
    assert done.status_code == 200 and done.json()["login"] == "grace"
    assert client.get(f"{BASE}/session").json()["login"] == "grace"
    assert client.get(f"{BASE}/auth/password-links/{issued.secret}").status_code == 404


def test_only_an_administrator_manages_accounts(signed_out: TestClient) -> None:
    _sign_in(signed_out, "ada")
    assert signed_out.get(f"{BASE}/people").status_code == 403
    refused = signed_out.post(f"{BASE}/people", json={"login": "eve", "name": "Eve"}, headers=CSRF)
    assert (refused.status_code, refused.json()["code"]) == (403, "not_permitted")


def test_an_administrator_adds_disables_and_resets_through_the_api(
    signed_out: TestClient, database: str
) -> None:
    _sign_in(signed_out, "root")

    added = signed_out.post(f"{BASE}/people", json={"login": "eve", "name": "Eve"}, headers=CSRF).json()
    assert added["link_path"].startswith("/dashboard/set-password/")
    # The response shows who added them by login; the record names them by id.
    assert added["person"]["created_by"] == "root"
    with ForemanStore(database) as store:
        root = store.get_person_by_login("root")
        assert store.get_person_by_login("eve").created_by == person_actor(root.id)
    listed = signed_out.get(f"{BASE}/people").json()["people"]
    assert [person["login"] for person in listed] == ["ada", "eve", "root"]
    assert all("password_hash" not in person for person in listed)

    eve = added["person"]["id"]
    assert signed_out.post(f"{BASE}/people/{eve}/disable", headers=CSRF).json()["person"]["disabled"] is True
    assert signed_out.post(f"{BASE}/people/{eve}/enable", headers=CSRF).json()["person"]["disabled"] is False
    reset = signed_out.post(f"{BASE}/people/{eve}/reset-password", headers=CSRF).json()
    assert reset["link_path"] != added["link_path"]
    made = signed_out.post(f"{BASE}/people/{eve}/administrator", json={"is_administrator": True}, headers=CSRF)
    assert made.json()["person"]["is_administrator"] is True
    assert signed_out.post(f"{BASE}/people/person-missing/disable", headers=CSRF).status_code == 404


def test_a_project_api_token_is_no_session(signed_out: TestClient, database: str) -> None:
    with ForemanStore(database) as store:
        _, secret = store.create_api_token(project_id="alpha", name="ci")
    response = signed_out.get(f"{BASE}/projects", headers={"Authorization": f"Bearer {secret}"})
    assert response.status_code == 403


# --- The CLI ----------------------------------------------------------------


def test_foreman_user_adds_lists_resets_and_disables(database: str, capsys: pytest.CaptureFixture[str]) -> None:
    with ForemanStore(database) as store:
        store.initialize()

    assert main(["user", "list", "--db", database]) == 0
    assert "foreman user add" in capsys.readouterr().out

    assert main(["user", "add", "Ada", "--name", "Ada Lovelace", "--administrator",
                 "--dashboard-url", "https://foreman.example/", "--db", database]) == 0
    out = capsys.readouterr().out
    link = next(line.strip() for line in out.splitlines() if "/dashboard/set-password/" in line)
    assert link.startswith("https://foreman.example/dashboard/set-password/")
    with ForemanStore(database) as store:
        people.set_password_with_link(store, link.rsplit("/", 1)[1], PASSWORD)
        assert store.get_person_by_login("ada").created_by != ""

    assert main(["user", "list", "--db", database]) == 0
    assert "- ada | Ada Lovelace | administrator" in capsys.readouterr().out
    assert main(["user", "add", "ada", "--db", database]) == 1
    assert "is taken" in capsys.readouterr().err
    assert main(["user", "disable", "ada", "--db", database]) == 1
    assert "only administrator" in capsys.readouterr().err
    assert main(["user", "reset", "ada", "--db", database]) == 0
    assert "/dashboard/set-password/" in capsys.readouterr().out
    assert main(["user", "reset", "nobody", "--db", database]) == 1
    assert "no person" in capsys.readouterr().err
