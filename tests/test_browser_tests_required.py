"""Where the browser tests must run (their CI job), one that would be skipped fails (FOR-355)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run_with_the_plugin_off(required: str | None) -> subprocess.CompletedProcess[str]:
    # The plugin is off, so every browser test is skipped before any fixture:
    # no browser, frontend or Postgres is needed.
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    env.pop("FOREMAN_REQUIRE_BROWSER_TESTS", None)
    if required is not None:
        env["FOREMAN_REQUIRE_BROWSER_TESTS"] = required
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "tests/test_e2e.py"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
    )


def test_the_ordinary_run_skips_the_browser_tests() -> None:
    ran = _run_with_the_plugin_off(None)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    # pytest's own last line, whole: a test that ran or failed adds its count to it.
    # A warning of a library is neither.
    # Not the rest of the output: on GitHub the suite prints a line there with the word "failed" (tests/conftest.py).
    assert re.fullmatch(r"\d+ skipped(, \d+ warnings?)? in .+", ran.stdout.splitlines()[-1]), ran.stdout


def test_a_skipped_browser_test_fails_where_they_are_required() -> None:
    ran = _run_with_the_plugin_off("1")
    assert ran.returncode == 1, ran.stdout + ran.stderr
    assert "this test was not run" in ran.stdout
    assert "skipped" not in ran.stdout.splitlines()[-1]
