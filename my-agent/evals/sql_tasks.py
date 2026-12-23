"""Executable SQLite business queries with independent Python row oracles."""
import json
import random
import re
import sqlite3 as sql
from contextlib import closing
from pathlib import Path

SCHEMA = """users(id INTEGER PRIMARY KEY);
orders(id INTEGER PRIMARY KEY, user_id INTEGER, day INTEGER, cents INTEGER, status TEXT)"""
RULES = """Return exactly one SQLite SELECT or WITH query, no prose. Window functions supported.
Schema: """ + SCHEMA + """
No nulls. Each order row is one event for a registered user. day=1..31.
Net means add paid cents, subtract refund cents, ignore pending. Include zero amounts.
Return only requested columns in the specified order."""
TASKS = {
    "E1": "Paid events worth at least 1000 cents: id,cents by cents descending then id ascending.",
    "E2": "For days having any paid event, day,paid event count,total paid cents by ascending day.",
    "E3": "List id of each user with no paid event (even if they have refunds), ascending.",
    "M1": "For every user including inactive: user id, net cents. Sort net descending, id ascending.",
    "M2": "For each paying user, take last paid event by day then highest event id. Return user id,event id,cents by ascending user id.",
    "M3": "For each paying user with at least two distinct paid days, return user id and second distinct paid day, ascending user id.",
    "H1": "For each paying user find longest run of consecutive distinct paid calendar days. Return user id, run length, earliest starting day among tied longest runs. Order by user id.",
    "H2": "For days 1 through 31 including gaps compute rolling three-calendar-day net cents (today and two prior days; days before 1 zero). Return only day,value of earliest day with highest rolling net.",
    "H3": "For every user with a paid event find first day strictly after their first paid day when cumulative net through end of that day is <= 0. Accumulate from day 1 including pre-payment refunds. Include days without events. Return user id,that day or NULL if none, ordered by user id.",
}
ORDER = ("E1", "M1", "H1", "E2", "M2", "H2", "E3", "M3", "H3")


def fixtures():
    """Public tests for repair; additional unseen rows are evaluated at the end only."""
    public = [{"users": [1, 2, 3, 4], "orders": [
        [1, 1, 1, 1200, "paid"], [3, 1, 1, 300, "paid"], [2, 1, 2, 500, "paid"],
        [4, 2, 7, 1000, "paid"], [5, 2, 8, 1000, "refund"], [6, 3, 7, 999, "pending"],
        [7, 1, 4, 100, "paid"], [8, 3, 2, 200, "refund"]]}]
    hidden = json.loads(Path(__file__).with_name("sql_holdout.json").read_text(encoding="utf8"))
    for seed in range(12):
        rng = random.Random(seed)
        users = [1, 3, 7, 8, 9]
        rows = [[i, rng.choice(users[:-1]), rng.randint(1, 31),
                 rng.choice([0, 1, 500, 999, 1000, 2100]), rng.choice(["paid", "paid", "refund", "pending"])]
                for i in range(1, 33)]
        hidden.append(dict(users=users, orders=rows))
    return public, hidden


def expected(task, data):
    """Compute rows independently of candidate SQL, with calendar gaps made explicit."""
    events = data["orders"]
    paid = [e for e in events if e[4] == "paid"]
    days = range(1, 32)

    def net(start, end, user=None):
        return sum(c * {"paid": 1, "refund": -1, "pending": 0}[s]
                   for _, u, d, c, s in events if start <= d <= end and user in (None, u))

    if task == "E1":
        return sorted([(i, c) for i, _, _, c, _ in paid if c >= 1000], key=lambda row: (-row[1], row[0]))
    if task == "E2":
        return [(d, len(group), sum(e[3] for e in group)) for d in days
                if (group := [e for e in paid if e[2] == d])]
    if task == "H2":
        return [max(((d, net(d-2, d)) for d in days), key=lambda row: row[1])]
    result = []
    for u in sorted(data["users"]):
        group = [e for e in paid if e[1] == u]
        dates = sorted({e[2] for e in group})
        if task == "E3" and not group:
            result.append((u,))
        elif task == "M1":
            result.append((u, net(1, 31, u)))
        elif task == "M2" and group:
            e = max(group, key=lambda x: (x[2], x[0]))
            result.append((u, e[0], e[3]))
        elif task == "M3" and len(dates) >= 2:
            result.append((u, dates[1]))
        elif task == "H1" and group:
            runs = []
            for start in dates:
                end = start
                while end + 1 in dates:
                    end += 1
                runs.append((u, end-start+1, start))
            result.append(max(runs, key=lambda x: x[1]))
        elif task == "H3" and group:
            result.append((u, next((d for d in days if d > dates[0] and net(1, d, u) <= 0), None)))
    return sorted(result, key=lambda x: (-x[1], x[0])) if task == "M1" else result


def _authorize(action, table, column, db, trigger):
    if action in (sql.SQLITE_SELECT, sql.SQLITE_RECURSIVE):
        return sql.SQLITE_OK
    if action == sql.SQLITE_READ and table in ("users", "orders"):
        return sql.SQLITE_OK
    if action == sql.SQLITE_FUNCTION and column in {
        "row_number", "rank", "dense_rank", "lag", "lead", "count", "sum", "avg", "min",
        "max", "coalesce", "ifnull", "nullif", "iif", "abs", "first_value", "last_value",
        "nth_value", "total", "round", "sign", "lower", "upper", "length", "substr"}:
        return sql.SQLITE_OK
    return sql.SQLITE_DENY


def evaluate(query, data):
    """One read-only statement over disposable data with instruction, row and size limits."""
    if len(query) > 6000 or not re.match(r"(?i)^(select|with)\b", query):
        raise ValueError("expected one SELECT or WITH")
    with closing(sql.connect(":memory:")) as db:
        db.executescript("CREATE TABLE " + SCHEMA.replace(";\n", ";\nCREATE TABLE "))
        db.executemany("INSERT INTO users VALUES (?)", [(u,) for u in data["users"]])
        db.executemany("INSERT INTO orders VALUES (?,?,?,?,?)", data["orders"])
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sql.SQLITE_LIMIT_LENGTH, 8192)
        db.setlimit(sql.SQLITE_LIMIT_COLUMN, 32)
        db.setlimit(sql.SQLITE_LIMIT_EXPR_DEPTH, 50)
        db.setlimit(sql.SQLITE_LIMIT_COMPOUND_SELECT, 40)
        db.setlimit(sql.SQLITE_LIMIT_VARIABLE_NUMBER, 0)
        db.set_authorizer(_authorize)
        ticks = iter(range(1500))
        db.set_progress_handler(lambda: next(ticks, None) is None, 1000)
        return db.execute(query).fetchmany(100)


def judge(task, query, cases):
    try:
        for data in cases:
            if evaluate(query, data) != expected(task, data):
                return "wrong rows or order"
    except (sql.Error, ValueError) as exc:
        return str(exc)[:100]
    return "pass"
