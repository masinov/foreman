# ADR-XXXX: People may sign in over plain http at addresses the operator names

- Status: accepted
- Date: 2026-12-14
- Decided with the owner: `docs/directions/sign-in-over-plain-http.md`
- Amends: ADR-0047 (section 3: "The browser holds only a cookie: an `HttpOnly`,
  `Secure`, `__Host-` session cookie")
- Builds on: ADR-0050 (people, sessions), ADR-0016 (the browser-origin defence)

## Context

ADR-0047 gave the browser one session cookie, `__Host-foreman-session`:
`HttpOnly`, `Secure`, with the `__Host-` prefix. A browser keeps a `Secure`
cookie only from an HTTPS page, or from `http://localhost`. The one exception
was a plain-http cookie, `foreman-session`, at `localhost` on the server's
own machine or through a port forward.

So a dashboard reached at any other address over plain http could not be
signed in to. The password was accepted, the browser dropped the cookie, and
the person was back at the sign-in page. The guides said to put a TLS proxy in
front.

That does not fit a common way of working: a team reaching a server on its
own private network or over a company VPN, at a private IP address or a name
only that network resolves.

- A public certificate authority does not issue a certificate for a private
  address, or for a name like `foreman.local`.
- A certificate authority made for the server must be installed as trusted on
  every person's computer.
- A public name that points at the private address (a dynamic DNS name)
  needs an outside account, and some company networks refuse such answers.
- `localhost` through a port forward is not how such a team works.

The traffic is often already encrypted between each person's computer and the
network, by the VPN.

## Decision

1. **The operator names the addresses where plain http signs in.** `foreman
   dashboard --plain-http-host HOST` (repeatable, or a comma-separated list),
   or the variable `FOREMAN_DASHBOARD_PLAIN_HTTP_HOSTS` when no flag is given
   (a service's `~/.config/foreman/server.env`). A value is a host name or an
   IP address, the one a browser opens, without a port. A URL, a network
   range or a wildcard is refused, and so is `0.0.0.0`.
2. **At a named address, over plain http, the session cookie is the plain
   one:** `foreman-session`, `HttpOnly`, `SameSite=Lax`, host-only, without
   `Secure`. It is the cookie `localhost` already had, and it is set and read
   only for a request over plain http whose `Host` is localhost or a named
   address.
3. **HTTPS is unchanged.** A request over HTTPS gets `__Host-foreman-session`
   (`Secure`) and never reads the plain cookie, at a named address too. So a
   server can serve both: HTTPS through a proxy for the people who use it, and
   plain http at a VPN address.
4. **Every address not named stays HTTPS-only,** as ADR-0047 decided. Nothing
   is named by default.
5. **The dashboard says so when it starts.** With names, it prints that
   passwords and session cookies cross the network unencrypted at those
   addresses, and that only addresses on an encrypted or trusted network
   should be named. Without names, on a network bind, the earlier notice
   names `--plain-http-host` beside the TLS proxy.

The CSRF header, the `Origin` check, `SameSite=Lax` and `HttpOnly` apply as
before: they do not depend on the scheme.

## Consequences

- A team on a VPN or a private network signs in at the address it already
  uses, with nothing to install and no outside account.
- At a named address the password and the session cookie travel in the clear
  between the VPN's end and the server, and on the network itself. Anyone who
  can read that traffic can take a session. That is the operator's choice,
  made per address, and the startup notice says it.
- A worker's credentials and project API tokens travel over the same
  dashboard address. This decision changes nothing for them. Over plain http
  they were already readable on the network, and the deploy guide's advice
  (a TLS proxy for a network) still applies.
- The browser treats a plain-http page at a network address as not secure:
  the clipboard is not offered to the page, so the copy buttons ask the person
  to select and copy the text (they already did when the browser refused).
