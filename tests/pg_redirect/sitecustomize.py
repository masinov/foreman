"""Start-up hook of a ``foreman`` command the suite runs on Postgres.

``tests/conftest.py`` puts this folder on ``PYTHONPATH`` when the suite runs
with ``FOREMAN_TEST_ENGINE=postgresql``, so a command started by a test opens
the same database as the test does for a path (``postgres_support``). It does
nothing otherwise, and never fails the program it starts.
"""

import os
import sys

if os.environ.get("FOREMAN_TEST_ENGINE", "").strip().lower() == "postgresql":
    try:
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        import postgres_support

        postgres_support.install_from_environment()
    except Exception:  # noqa: BLE001 - a program that is not Foreman's goes on as it is
        pass
    finally:
        try:
            sys.path.remove(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        except ValueError:
            pass
