# ADR-0048: Foreman Supports Python 3.12 Only

- **Status:** accepted (owner, 2026-12-03, `docs/directions/python-3-12-only.md`)
- **Date:** 2026-12-03
- **Direction:** `docs/directions/python-3-12-only.md`
- **Amends:** ADR-0032 (the layers check now runs on every Python job)

## Decision

Foreman supports one Python version: 3.12. `pyproject.toml` says
`requires-python = ">=3.12"` and ruff targets `py312`. CI tests that version
only: the Python job's matrix is `(3.12, sqlite)` and `(3.12, postgresql)`.
No shim, dependency or marker exists for an older Python.

Raising the supported version is a decision recorded by amending this ADR.
This is not a policy of supporting several versions.

## Why

Supporting 3.10 beside 3.12 cost bugs only one version showed (a time ending in
`Z` that 3.10's `fromisoformat` cannot read), checks that ran on one job only
(import-linter needs 3.11), and shims kept for 3.10. Python 3.10 reached its end
of life in October 2026.
