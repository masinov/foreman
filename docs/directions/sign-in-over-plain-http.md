# Signing in over plain http, on a VPN or a private network

- Date: 2026-12-14, the owner, in a conversation with Claude
- Led to: `docs/adr/new-plain-http-sign-in.md`

## What happened

The owner's dashboard is on a server they reach from their own computer over a
company VPN, at the server's private IP address. Signing in failed: the
password was accepted and the browser dropped the `Secure` session cookie,
which a browser keeps only over HTTPS or from `localhost`. Claude first said to
open the dashboard through `localhost` (a port forward), then set up an HTTPS
proxy with a certificate authority made for the server, which every person
would have to install as trusted.

## The owner's words

On being told to use localhost:

> I am never going to connect using local host. For god's sake why do you all
> do the same!? I am developing in a remote machine and connecting through my
> pc through vpn!

On the certificate every computer would have to install:

> What? Every user has to copy a certificate through ssh?

> I don't have hosting or a company's certificate

On the options (a free dynamic DNS name with a public certificate, or letting
Foreman sign in over plain http at named addresses):

> Let's allow dropping https. Add the feature without removing the support for
> https for people who want to use it.

## Claude's notes (2026-12-14)

- A name like `foreman.local` does not help: no public certificate authority
  issues one for it, and such names are announced on the local network only, so
  they do not cross a VPN.
- A public certificate authority does not issue a certificate for a private IP
  address either.
- What this costs is written in the ADR: at a named address the password and
  the session cookie are not encrypted by Foreman, so the setting is for
  addresses on a network that is itself encrypted (the VPN) or trusted.
