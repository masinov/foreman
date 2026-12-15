# agy, the Antigravity CLI, as a backend

- Date: 2026-12-15, the owner, in a conversation with Claude
- Led to: `docs/adr/new-agy-backend.md`

## The owner's words

> New task: implement agy support on foreman. I think it is already installed
> in this machine. Tell me if you need me to log in or anything for the tests.

## What it became

agy is a third backend beside Claude Code and Codex: a role may run on it with
any model agy offers (Gemini's, and the Claude models agy serves). What it
cannot do, and why, is in the ADR.
