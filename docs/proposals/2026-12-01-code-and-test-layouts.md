# Proposal: Code and Test Layouts Across Stacks, and Test Records in SQLite

- **Status:** open, for the owner to decide.
- **Date:** 2026-12-01
- **Task:** FOR-147 (`docs/directions/how-tests-are-recorded-and-laid-out.md`, ADR-0040 item 10).

## 1. Problem

Agents currently see flat test folders (`tests/test_*.py` with 120+ files in Foreman itself) and often embed task/sprint IDs in file names or comments because no structured record tracks why or when a test was added. Meanwhile, `foreman init` now works across multiple target ecosystems (Python, JS/TS, Go, Rust, C# / .NET for Windows desktop plugins), each with its own natural conventions.

## 2. Proposal Summary

Follow the direction in `docs/directions/how-tests-are-recorded-and-laid-out.md`:

1. **Keep test metadata out of filenames and comments, and store it in SQLite:**
   - The test name and docstring describe the **behaviour** under test and why it matters.
   - Execution needs (browser, slow, integration) live as language-native markers (`@pytest.mark`, vitest tags, xUnit traits) so suites run the same outside Foreman.
   - Foreman records per-test identity `(path, suite, name)` across runs (from JUnit XML reports already collected by `_builtin:run_tests`) in SQLite: first seen, last seen, pass/fail/skip history, duration, flakiness, and links to criteria, tasks, merges, findings, and escapes.
   - Coverage-to-module edges are measured by tools (`coverage.py`, `v8`, `coverlet`), never maintained by hand comments.

2. **Convention-first layouts per language stack (recorded in `AGENTS.md` by `foreman init`):**

   | Stack | Source layout | Test layout | Command |
   |---|---|---|---|
   | **Python** | Package modules by domain (`<pkg>/<area>/`) or `src/` | `tests/<component>/test_<behaviour>.py` plus `tests/journeys/` for end-to-end flows | `./venv/bin/python -m pytest tests -q` |
   | **JS / TS** | `src/` or `frontend/src/` grouped by page/feature | Co-located `*.test.{js,jsx,ts,tsx}` beside components; shared harness in `src/testing/` | `npm test -- --run` |
   | **Go** | Packages by area (`cmd/`, `internal/`, `pkg/`) | Idiomatic `*_test.go` beside code; `tests/` only for multi-package integration | `go test ./...` |
   | **Rust** | `src/` modules | Inline `#[cfg(test)]` unit modules; integration suites in `tests/` | `cargo test` |
   | **C# / .NET** | Solution `<Project>/` folders | Companion `<Project>.Tests/` matching component areas (`*Tests.cs`) | `dotnet test` |

3. **Rules enforced for new code and non-destructive adoption:**
   - Never relocate existing test suites automatically without an explicit human migration task (moving files resets `(path, name)` history unless tracked as a rename).
   - Shared test helpers live in one documented helper module per suite; test files never import sibling test files directly.
   - `foreman init` detects existing stacks non-destructively, emits the `<!-- foreman:layout --> ... <!-- /foreman:layout -->` map in `AGENTS.md`, and creates `docs/adr/README.md`, `changes/README.md`, and `docs/ARCHITECTURE.md` only when absent.

## 3. Rollout

- **Landed now (ADR-0040 item 10):** Non-destructive multi-stack layout detection and `AGENTS.md` / `docs/ARCHITECTURE.md` / `changes/README.md` / `docs/adr/README.md` scaffolding in `foreman init`.
- **Next (Phase 3 / Stage 5):** Schema tables (`test_cases`, `test_case_runs`, `test_case_links`) populated from JUnit XML reports, plus gradual migration of Foreman's own flat `tests/` directory into component folders in one dedicated clean-up task before historical tracking begins.
