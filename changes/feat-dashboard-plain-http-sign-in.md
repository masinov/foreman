# People sign in over plain http at the addresses the server names, for a VPN or a private network

- `foreman dashboard --plain-http-host <address>` (repeatable or comma-separated), or `FOREMAN_DASHBOARD_PLAIN_HTTP_HOSTS` in the service's `server.env`, names the host names or IP addresses where people sign in over plain http. Until now only `localhost` could; any other address needed HTTPS, and signing in there silently bounced back to the sign-in page.
- At a named address over plain http the session cookie is `foreman-session` without `Secure`; over HTTPS it is still `__Host-foreman-session` with `Secure`, so a TLS proxy keeps working beside it. Addresses not named still need HTTPS, and none is named by default.
- The dashboard prints at start that passwords and session cookies cross the network unencrypted at the named addresses. Name only addresses on a VPN or a trusted network.
- ADR `docs/adr/new-plain-http-sign-in.md` amends ADR-0047 §3; the owner's direction is `docs/directions/sign-in-over-plain-http.md`.
