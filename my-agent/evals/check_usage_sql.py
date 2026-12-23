"""Trusted standalone checker. Only read-only SQLite on disposable synthetic data."""
import json
import re
import sqlite3
import sys
from contextlib import closing

SCHEMA = "CREATE TABLE snapshots(seq INTEGER PRIMARY KEY, job TEXT NOT NULL, tokens INTEGER)"
CASES = [
    ([], 0),
    ([(1, "a", 75), (2, "a", 42), (3, "b", 5)], 47),
    ([(4, "a", None), (3, "a", 100)], None),
    ([(1, "a", None), (3, "b", 3), (2, "a", 4)], 7),
    ([(2, "a", -1), (1, "a", 1), (3, "b", 2)], None),
    ([(6, "a", 2), (2, "b", 4), (1, "a", -1), (3, "b", 0)], 2),
    ([(5, "a", 5), (8, "b", 5), (7, "b", 7)], 10),
]


def allow(action, table, column, *_):
    """The only readable table is snapshots. Disallow extensions and external databases."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and table == "snapshots":
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and column in {
            "sum", "total", "count", "min", "max", "row_number", "rank", "dense_rank",
            "coalesce", "ifnull", "iif", "nullif", "first_value", "last_value"}:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def valid(text, cases=CASES, *, strict=False):
    """Reject prose, extra statements, wrong rows or excessive work."""
    text = text.strip()
    fence = re.fullmatch(r"```(?:sql|sqlite)?\s*(.*?)\s*```", text, re.I | re.S)
    sql = fence[1].strip() if fence else text
    if len(sql) > 5000 or not re.match(r"(?i)^(select|with)\b", sql):
        return False
    for rows, expected in cases:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute(SCHEMA)
            db.executemany("INSERT INTO snapshots VALUES (?,?,?)", rows)
            db.execute("PRAGMA query_only = ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8192)
            db.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 50)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 24)
            db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 0)
            db.set_authorizer(allow)
            ticks = iter(range(200))
            db.set_progress_handler(lambda: next(ticks, None) is None, 1000)
            try:
                result = db.execute(sql).fetchmany(2)
                if result != [(expected,)] or (strict and type(result[0][0]) is not type(expected)):
                    return False
            except (sqlite3.Error, ValueError):
                return False
    return True


if __name__ == "__main__":
    ok = valid(sys.stdin.buffer.read().decode("utf8"))
    print(json.dumps(dict(passed=ok, evidence="7 SQLite fixtures passed" if ok
                          else "query or fixture mismatch")))
