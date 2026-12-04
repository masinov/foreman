"""The SQL fragments the store's modules share, written once each."""

from __future__ import annotations

#: Held by the one process that migrates a database ("Foreman").
MIGRATION_ADVISORY_LOCK = 0x466F72656D616E
#: The lock every write transaction takes first and holds to its end, so
#: writers take turns: a read-check-write inside one transaction means what it
#: says, and rows can be locked in any order without a deadlock.
WRITER_ADVISORY_LOCK = 0x466F72656D616F

#: Opens a write transaction.
BEGIN_WRITE = f"BEGIN; SELECT pg_advisory_xact_lock({WRITER_ADVISORY_LOCK})"

#: The database's clock, as a value comparable with the time columns. Not
#: ``now()``: that is the time the transaction began.
CLOCK_NOW = "clock_timestamp()"


def json_text(column: str, key: str) -> str:
    """``json_text("payload_json", "sha")``: a JSON object's key as text."""

    return f"({column}::json ->> '{key}')"


def json_path_text(column: str, *path: "str | int") -> str:
    """``json_path_text("operations_json", 0, "kind")``: the text at a path of keys and indexes."""

    return f"({column}::json #>> '{{{','.join(str(step) for step in path)}}}')"


def json_values(parameter: str) -> str:
    """A subquery with one column, ``value``: the text of each element of a JSON array given as one parameter."""

    return f"(SELECT value FROM json_array_elements_text(({parameter})::json) AS element(value))"


def json_pairs(parameter: str) -> str:
    """A subquery with columns ``first`` and ``second``: each pair of a JSON array of two-element arrays."""

    return (
        "(SELECT pair ->> 0 AS first, pair ->> 1 AS second "
        f"FROM json_array_elements(({parameter})::json) AS element(pair))"
    )


def seconds_between(later: str, earlier: str) -> str:
    """``seconds_between("completed_at", "started_at")``: later minus earlier, in seconds."""

    return f"extract(epoch FROM ({later}::timestamptz - {earlier}::timestamptz))"


def clock_offset(seconds: str) -> str:
    """``clock_offset("CAST(%s AS DOUBLE PRECISION)")``: the database's clock that many seconds from now."""

    return f"(clock_timestamp() + ({seconds}) * interval '1 second')"


def group_concat(expression: str, separator: str) -> str:
    """``group_concat("name", ", ")``: the values of a group joined."""

    quoted = "'" + separator.replace("'", "''") + "'"
    return f"string_agg(({expression})::text, {quoted})"


def as_instant(expression: str) -> str:
    """A time column or expression as a value that orders by instant."""

    return f"({expression})::timestamptz"


def like_nocase(column: str, pattern: str) -> str:
    """A condition: the column matching a pattern whose ``\\`` escapes, without regard to case."""

    return f"{column} ILIKE {pattern} ESCAPE '\\'"


def json_object(*pairs: str) -> str:
    """``json_object("'tag'", "x.tag")``: a JSON object from key and value expressions."""

    return f"json_build_object({', '.join(pairs)})"


def as_text(column: str) -> str:
    """A column as text, to be matched by ``LIKE``."""

    return f"({column})::text"
