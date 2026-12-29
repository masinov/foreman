"""Screenshots of dashboard pages for a review, at desktop and phone widths.

Usage, from a checkout with its own virtualenv (the sandbox has one):

    ./venv/bin/python scripts/review_screenshots.py /dashboard/projects/foreman [more paths]

It builds the frontend, copies Foreman's database into a copy of its own
(a database and a role made for
the review in a Postgres container Foreman starts, removed when the script ends), serves this checkout's dashboard
from that copy on a free port on localhost, and writes ``.review/<page>-1440.png`` and
``.review/<page>-390.png`` for each path, or one for each of ``--widths`` (``--widths 390,1024,1440,1920``
for a pass over every page). The live database and the live
dashboard are never touched. In a review sandbox the copy is the one the review
was given (``.review/live.url``) and stays: run the script as often as you like,
one run at a time. A picture stays until its own page is taken again.
Needs the ``e2e`` extra (Playwright) and a Chromium-family browser: Playwright's
own, or one found on the PATH.
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import re
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from foreman.store import ForemanStore
from foreman.store.addresses import is_database_address
from foreman.store.review_copy import (
    POSTGRES_COPY_FILE, copy_failure, make_review_copy,
)

WIDTHS = (1440, 390)
#: A window's height: a phone's, or a desktop's.
PHONE_HEIGHT, DESKTOP_HEIGHT = 844, 900
PHONE_WIDTH = 760
#: Browsers that take pictures at once: a page mostly waits for its answers, and the server is shared with other work.
AT_ONCE = 4
BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")


def browser_proxy() -> dict[str, str] | None:
    """The proxy the environment names, for a browser, which does not read the variables itself.

    In a review sandbox the only way out is Claude Code's proxy. The dashboard
    itself, on this machine, is reached directly, and its pages load nothing
    from anywhere else, their fonts included; a page of an older branch may.
    """

    server = next(
        (os.environ[name] for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")
         if os.environ.get(name)),
        None,
    )
    if not server:
        return None
    # The browser takes a proxy's login apart from its address; Claude Code's
    # sandbox proxy has one in its URL (``http://user:password@127.0.0.1:3128``).
    parts = urllib.parse.urlsplit(server)
    proxy = {"server": server, "bypass": "127.0.0.1,localhost"}
    if parts.username:
        netloc = parts.hostname or ""
        if parts.port:
            netloc = f"{netloc}:{parts.port}"
        proxy["server"] = urllib.parse.urlunsplit((parts.scheme, netloc, "", "", ""))
        proxy["username"] = urllib.parse.unquote(parts.username)
        proxy["password"] = urllib.parse.unquote(parts.password or "")
    return proxy


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


DATABASE_URL_ENV = "FOREMAN_DATABASE_URL"


def preview_database(source: str, out: Path, *, given_by_review: bool):
    """The database the dashboard is served from: (location, drop), or an error message.

    The address a review sandbox was given (``.review/live.url``) is already a
    database of its own, made for the review: it is used as it is. Any other
    address is the server's: its rows are copied into a database and role of
    their own in a container Foreman starts, removed by ``drop`` when the
    script ends.
    """

    if given_by_review:
        return source, lambda: None, None
    with ForemanStore(source) as store:
        copy = make_review_copy(store, None, out)
    if copy is None:
        return None, None, "Could not make a copy of the database: see .review/copy-failed.txt (it needs docker or podman, and the image postgres:17-alpine)."
    return copy.location, copy.drop, None


def configured_address() -> str | None:
    """The database `foreman db setup` configured for the person running this, if there is one."""

    from foreman.cli.common import CliResolutionError, configured_database

    try:
        return configured_database()
    except CliResolutionError:
        return None


def missing_database_message(source: str, out: Path) -> str:
    """What to say when there is no database: why the review's copy failed, when it did, else where none was found."""

    reason = copy_failure(out)
    if reason:
        return (
            "This review has no database: the copy Foreman was to give it could not be made "
            f"(.review/copy-failed.txt).\n{reason}\nSay in your review that no page could be looked at, "
            "or give a database with --db."
        )
    return "No database: give its postgresql:// address with --db or in $FOREMAN_DATABASE_URL."


def wait_for(url: str, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2):
                return
        except OSError:
            time.sleep(0.5)
    raise SystemExit(f"The preview dashboard did not answer at {url}.")


def main_checkout(root: Path) -> Path:
    """The main checkout a worktree or sandbox belongs to (where the database lives)."""

    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"], cwd=root, capture_output=True, text=True,
        stdin=subprocess.DEVNULL, check=True,
    )
    return (root / common.stdout.strip()).resolve().parent


def parse_widths(text: str) -> tuple[int, ...]:
    """``390,1024`` as numbers, for ``--widths``."""

    try:
        widths = tuple(dict.fromkeys(int(part) for part in text.split(",")))
    except ValueError:
        raise argparse.ArgumentTypeError(f"widths are whole numbers with commas between them, not {text!r}") from None
    if any(not 200 <= width <= 4000 for width in widths):
        raise argparse.ArgumentTypeError("a width is between 200 and 4000 pixels")
    return widths


def page_name(path: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-") or "root"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", help="Dashboard paths, e.g. /dashboard/projects/foreman")
    parser.add_argument(
        "--db",
        default=None,
        help="The postgresql:// address of the database to copy (default: the database a review sandbox is given, .review/live.url, else $FOREMAN_DATABASE_URL, else the one `foreman db setup` configured).",
    )
    parser.add_argument(
        "--widths", type=parse_widths, default=WIDTHS,
        help="The widths of the window, with commas between them (default: 1440,390).",
    )
    parser.add_argument("--no-build", action="store_true", help="Use the bundle already built.")
    parser.add_argument(
        "--signed-out",
        action="store_true",
        help="Open the pages as somebody who is not signed in (the sign-in page); the files are named signed-out-<page>.",
    )
    args = parser.parse_args()

    root = Path.cwd()
    out = root / ".review"
    out.mkdir(exist_ok=True)
    # A review sandbox is given a database of its own, its address at
    # .review/live.url: it cannot reach the live database.
    given = out / POSTGRES_COPY_FILE
    given_by_review = False
    if args.db:
        source = args.db
    elif given.is_file():
        source, given_by_review = given.read_text(encoding="utf-8").strip(), True
    elif (os.environ.get(DATABASE_URL_ENV) or "").strip():
        source = os.environ[DATABASE_URL_ENV].strip()
    else:
        source = configured_address() or ""
    if not is_database_address(source):
        print(missing_database_message(source, out), file=sys.stderr)
        return 2
    if not args.no_build:
        # No update check: in a review sandbox the registry is out of reach.
        subprocess.run(["npm", "--prefix", "frontend", "run", "build"], check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, env={**os.environ, "NPM_CONFIG_UPDATE_NOTIFIER": "false"})
    location, drop, problem = preview_database(source, out, given_by_review=given_by_review)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    try:
        return serve_and_shoot(root, out, location, args.paths, signed_out=args.signed_out, widths=args.widths)
    finally:
        drop()


#: Who the pages are opened as, in the copy.
PREVIEW_LOGIN = "review"


def preview_session(location: str) -> str:
    """Sign a person in on the copy and return their session's secret.

    Every dashboard route needs a session (ADR-0050), and a copy carries no
    people: one is made for the pictures, in the copy alone, with a password
    nobody keeps. A review's copy outlives the run, so a later run finds that
    person there and signs them in again, with a new password; the session of
    the run before ends.
    """

    import secrets

    from foreman.api.sessions import SESSION_COOKIE
    from foreman.mutations import people

    with ForemanStore(location) as store:
        if store.get_person_by_login(PREVIEW_LOGIN) is None:
            issued = people.add_person(
                store, login=PREVIEW_LOGIN, name="Review", administrator=True, actor="review_screenshots"
            )
        else:
            issued = people.reset_password(store, PREVIEW_LOGIN, actor="review_screenshots")
        signed = people.set_password_with_link(store, issued.secret, secrets.token_urlsafe(24))
    return f"{SESSION_COOKIE}={signed.secret}"


async def take_pictures(
    base: str, out: Path, paths: list[str], widths: tuple[int, ...], headers: dict[str, str], prefix: str = "",
) -> None:
    """A picture of each path at each width, by ``AT_ONCE`` browsers."""

    from playwright.async_api import async_playwright

    executable = next((shutil.which(name) for name in BROWSERS if shutil.which(name)), None)
    options: dict[str, object] = {"executable_path": executable} if executable else {}
    proxy = browser_proxy()
    if proxy:
        options["proxy"] = proxy
    waiting = [(path, width) for path in paths for width in widths]

    async def work(playwright) -> None:
        # A browser of its own: whole-page pictures taken at once in one browser get pieces of each other.
        browser = await playwright.chromium.launch(**options)
        context = await browser.new_context(extra_http_headers=headers)
        while waiting:
            path, width = waiting.pop(0)
            page = await context.new_page()
            height = PHONE_HEIGHT if width <= PHONE_WIDTH else DESKTOP_HEIGHT
            await page.set_viewport_size({"width": width, "height": height})
            await page.goto(f"{base}{path}")
            await page.wait_for_load_state("networkidle")
            target = out / f"{prefix}{page_name(path)}-{width}.png"
            await page.screenshot(path=str(target), full_page=True)
            await page.close()
            print(target)
        await browser.close()

    async with async_playwright() as playwright:
        await asyncio.gather(*(work(playwright) for _ in range(min(AT_ONCE, len(waiting)))))


def serve_and_shoot(
    root: Path, out: Path, location: str, paths: list[str], *, signed_out: bool = False, widths: tuple[int, ...] = WIDTHS,
) -> int:
    # The address (with its password) goes by environment, not by argument,
    # which ``ps`` would show.
    env = {k: v for k, v in os.environ.items() if k not in ("FOREMAN_DB", DATABASE_URL_ENV)}
    if is_database_address(location):
        env[DATABASE_URL_ENV] = location
        # Inside an agent's step the command line opens only a database on the
        # step's own test server. This copy was made for the step: it is one.
        env["FOREMAN_TEST_POSTGRES_URL"] = location
        database_args: list[str] = []
    else:
        database_args = ["--db", location]
    # The dashboard no longer migrates when it opens (a deploy step since
    # FOR-87): the copy is brought to this checkout's schema, so a branch that
    # adds a migration can still be looked at.
    migrated = subprocess.run(
        [str(root / "venv/bin/foreman"), "db", "migrate", *database_args],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env,
    )
    if migrated.returncode != 0:
        print(f"Could not migrate the copy of the database:\n{migrated.stderr or migrated.stdout}", file=sys.stderr)
        return 1

    cookie = preview_session(location)
    port = free_port()
    log = (out / "dashboard.log").open("w")
    server = subprocess.Popen(
        [str(root / "venv/bin/foreman"), "dashboard", *database_args, "--port", str(port)],
        stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env,
    )
    try:
        try:
            wait_for(f"http://127.0.0.1:{port}/dashboard")
        except SystemExit:
            log.flush()
            print((out / "dashboard.log").read_text(encoding="utf-8")[-2000:], file=sys.stderr)
            raise
        # Sent as a header: the cookie is Secure, and this page is plain http.
        headers = {} if signed_out else {"Cookie": cookie}
        prefix = "signed-out-" if signed_out else ""
        asyncio.run(take_pictures(f"http://127.0.0.1:{port}", out, paths, widths, headers, prefix))
    finally:
        server.terminate()
        server.wait(timeout=10)
        log.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
