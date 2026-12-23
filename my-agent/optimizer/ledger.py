"""Local two-resource ledger. A database is one budget window, not one process."""
import sqlite3
from contextlib import closing, contextmanager
from decimal import Decimal, localcontext

from .router import number, plan


@contextmanager
def _transaction(path):
    with closing(sqlite3.connect(path, timeout=5)) as db, db, localcontext() as ctx:
        ctx.prec = 96
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS limits (cash TEXT, plus TEXT)")
        db.execute("""CREATE TABLE IF NOT EXISTS allocations (
            request_id TEXT PRIMARY KEY, cash TEXT NOT NULL, plus TEXT NOT NULL,
            settled INTEGER NOT NULL DEFAULT 0)""")
        db.execute("CREATE TABLE IF NOT EXISTS incidents (request_id TEXT PRIMARY KEY)")
        yield db


def _remaining(db):
    cash, plus = map(Decimal, db.execute("SELECT cash, plus FROM limits").fetchone())
    for c, q in db.execute("SELECT cash, plus FROM allocations"):
        cash -= Decimal(c)
        plus -= Decimal(q)
    return cash, plus


def reserve(path, request_id, spec):
    """Serialize selection and hold both worst-case amounts before any external call."""
    if not isinstance(request_id, str) or not request_id.strip():
        raise ValueError("request_id required")
    with _transaction(path) as db:
        if db.execute("SELECT 1 FROM allocations WHERE request_id=?", (request_id,)).fetchone():
            raise ValueError("request already reserved")
        if db.execute("SELECT 1 FROM incidents").fetchone():
            raise ValueError("window frozen after cap violation")
        limits = tuple(number(spec.get(k, 0)) for k in ("cash_limit", "plus_limit"))
        saved = db.execute("SELECT cash, plus FROM limits").fetchone()
        if not saved:
            db.execute("INSERT INTO limits VALUES (?,?)", tuple(map(str, limits)))
        elif tuple(map(Decimal, saved)) != limits:
            raise ValueError("budget window limits changed")
        cash, plus = _remaining(db)
        result = plan(dict(spec, cash_limit=cash, plus_limit=plus))
        chosen = result["selected"]
        if chosen:
            db.execute("INSERT INTO allocations VALUES (?,?,?,0)",
                       (request_id, chosen["cap"], chosen["plus_cap"]))
        return result


def settle(path, request_id, cash, plus):
    """Keep full reservations on unknown usage. Repeated identical receipts are safe."""
    with _transaction(path) as db:
        row = db.execute("SELECT cash, plus, settled FROM allocations WHERE request_id=?",
                         (request_id,)).fetchone()
        if not row:
            raise ValueError("missing reservation")
        if cash is None or plus is None:
            return False
        actual = number(cash), number(plus)
        cap = tuple(map(Decimal, row[:2]))
        if row[2] and actual != cap:
            raise ValueError("conflicting receipt")
        if any(x > y for x, y in zip(actual, cap)):
            db.execute("INSERT OR IGNORE INTO incidents VALUES (?)", (request_id,))
            return False
        db.execute("UPDATE allocations SET cash=?, plus=?, settled=1 WHERE request_id=?",
                   (str(actual[0]), str(actual[1]), request_id))
        return True


def freeze(path, request_id):
    """Block new dispatch when the adapter violates a per-attempt cap."""
    with _transaction(path) as db:
        db.execute("INSERT OR IGNORE INTO incidents VALUES (?)", (request_id,))
