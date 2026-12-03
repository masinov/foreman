"""The errors a database raises, as one name each, whichever engine is behind the store.

Code outside ``foreman/store`` catches these and never ``sqlite3`` or
``psycopg`` errors, which it may not import (``.importlinter``,
``tests/test_layers.py``).
"""

from __future__ import annotations

import sqlite3

import psycopg

#: Anything the database refused or failed at: a lock, a constraint, a lost connection.
DATABASE_ERRORS: tuple[type[BaseException], ...] = (sqlite3.Error, psycopg.Error)

#: A constraint the database enforces and a write broke: a unique key, a check, a reference.
INTEGRITY_ERRORS: tuple[type[BaseException], ...] = (sqlite3.IntegrityError, psycopg.IntegrityError)
