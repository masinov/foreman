# Signing in: people, passwords and sessions

Every dashboard route needs a signed-in person (ADR-0050, ADR-0047 §3). The
accounts are Foreman's own: no outside provider and no mail server.

## The first administrator

On the machine the server runs on:

    foreman user add ada --name "Ada Lovelace" --administrator

It prints a link, `<dashboard address>/dashboard/set-password/<secret>`. Open
it, choose a password (at least 10 characters), and you are signed in. The
link works once and for 72 hours; it is printed and not stored.

The address in the link is `--dashboard-url`, else `$FOREMAN_DASHBOARD_URL`,
else `http://localhost:8080`. Set the variable on a server people reach under
another name.

## The commands

`foreman user` works on the server's own machine and needs no sign-in: it
needs the database's address (`~/.config/foreman/database.toml`), which only
someone on that machine can read. It is the way back in when every
administrator is locked out.

| Command | What it does |
|---|---|
| `foreman user add <login> [--name N] [--administrator]` | adds a person and prints their link |
| `foreman user list [--json]` | everyone, with administrator, disabled, or no password yet |
| `foreman user reset <login>` | ends their sessions and prints a new link; the old password works until the link is used |
| `foreman user disable <login>` | they cannot sign in and their sessions end; records keep their name |
| `foreman user enable <login>` | they sign in again with the password they had |
| `foreman user administrator <login> [--remove]` | makes them an administrator, or stops them being one |

A person is disabled, never deleted. The last administrator who can sign in
cannot be disabled or stop being one.

An administrator does the same from the API (`GET|POST /api/v1/people`,
`POST /api/v1/people/{id}/reset-password|disable|enable|administrator`). The
dashboard has no page for it yet: that comes with owners and members
(ADR-0050's build order, 2).

## What the server keeps

- **A password** as an Argon2id hash.
- **A session** as the SHA-256 of the cookie's value. It lasts 30 days from
  its last use and ends at sign-out, at a password reset, and when the person
  is disabled.
- **A link** as the SHA-256 of its secret. A new link ends the one before.
- **Wrong passwords** per login: after 10 in a row, sign-in for that login
  waits 15 minutes. Sign-in never says whether a login exists.

The three tables (`people`, `sessions`, `password_links`) are not readable
by an agent session's database login and are left out of a review's copy of
the database.

## The browser

The browser holds one cookie, `__Host-foreman-session`: `HttpOnly`, `Secure`,
`SameSite=Lax`. Two things follow.

- **A browser keeps it only over HTTPS.** A server that people reach over a
  network needs a TLS proxy in front (`foreman dashboard` says so when it
  binds to anything but loopback), and the proxy must pass the `Host` header
  on.
- **Plain http works on this machine only.** A dashboard opened as
  `http://localhost` or `http://127.0.0.1` (on the server, or through an SSH
  or editor port forward) gets the same cookie under the name
  `foreman-session`, without the prefix and without `Secure`, because a
  browser refuses a `__Host-` cookie over http. That cookie is neither set nor
  read for a request to any other host name. Checked in Chrome on both
  addresses (2026-12-04).
- **A request that changes something carries `X-Foreman-Csrf`.** The
  dashboard sends it; a page on another origin cannot.

## What is not behind sign-in

- **Intake** (`POST /api/v1/projects/{id}/intake`) takes a project API token
  (`foreman token create`), as before. That token opens nothing else.
- **The CLI on the server's machine** acts as before, and the engine with it,
  until the CLI signs in (ADR-0050's build order, 4).

## What went away

The shared dashboard token: `foreman dashboard --token`, `--token-file`,
`--allow-insecure-network`, `FOREMAN_DASHBOARD_TOKEN`, `X-Foreman-Token` on
dashboard routes and `?token=` on the event stream. A script that called the
API with it has no credential until personal tokens land with the CLI's
sign-in.
