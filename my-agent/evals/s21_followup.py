"""Fresh batch, frozen after S21. No regrading or reuse of original GPT outcomes."""
from decimal import Decimal
from getpass import getpass
from itertools import product
import json
import os
import random
import sys

from optimizer.batch_tools import reconcile, ci_plan, extract
from optimizer.beijing_batch import verified_batch
from . import s21 as old
from .s21_cases import sql, RULE, FAMILIES, ledger
from .s21 import p, request, MODELS, DB, read, write, run

OUT = p.HOME / "s21b"
RECORDS = [
    [["x", 82], ["y", 4], ["x", 1]],
    [["x", True], ["y", 5], ["z", 6], ["x", 0], ["y", None]],
    [["k", 8], ["r", False], ["y", 0], ["z", -2], ["k", None], ["r", 5], ["d", 0], ["x", 19]],
]
LOADS = [
    (6, [[3, 4, -1], [2, 5, -1], [4, 9, -1]]),
    (9, [[2, 4, -1], [4, 8, 0], [6, 11, -1], [3, 7, -1], [5, 10, 0]]),
    (16, [[3, 4, -1], [6, 12, 0], [2, 3, -1], [5, 10, 2], [4, 9, 1], [2, 5, 3], [5, 11, 0], [1, 2, 5]]),
]
SQL = ["Count distinct jobs that ever had a null snapshot.",
       "Count jobs whose latest snapshot has exactly zero tokens but some earlier snapshot was positive.",
       "Count jobs with at least two snapshots whose first value is invalid, latest value is valid, and at least one strictly intermediate positive value exists."]
MUTANTS = [("bool", "zero"), ("first", "neg", "skip"), ("max", "any", "bool", "zero")]
TEXT = {"bool": "treat booleans as integers", "zero": "treat zero as invalid",
        "neg": "accept negative integers", "skip": "replace invalid final counts with 0",
        "first": "use first snapshot per job", "max": "use maximum valid count per job, null if no valid count for some job",
        "any": "reject any invalid row even when later replaced"}
TASKS = []
for level in range(3):
    cap, items = LOADS[level]
    TASKS.extend([
        old.TEST[0].split("Count the jobs")[0]+SQL[level],
        RULE+"Return [sum of valid final counts, sorted invalid final job IDs] as a JSON array. Rows="+json.dumps(RECORDS[level]),
        old.TEST[2].replace("limit of 9", f"limit of {cap}").split("list. ")[0]+"list. Return ONLY that JSON list. "+json.dumps(items),
        RULE+"Return ONLY a JSON array of 1 to 4 test ledgers. Each ledger contains 1..4 rows. "
        "Shape example [[[\"a\",1]]]. Job must be a or b, count in [-1,0,1,2,null,true,false]. "
        "Distinguish every mutant from the correct result on at least one ledger: "+
        "; ".join(TEXT[m] for m in MUTANTS[level])+".",
    ])


def sql_fixture(level, hidden):
    """Extreme rows are public. Independent stress includes non-consecutive sequences."""
    rng = random.Random(771 if hidden else 881)
    for n in (range(24, 65) if hidden else [0,1,4,7,11,16,20]):
        rows = [(3*i+1, rng.choice("abcde"), rng.choice([None, -1, 0, 1, 2**62])) for i in range(n)]
        rng.shuffle(rows)
        by = {}
        for _, job, count in sorted(rows):
            by.setdefault(job, []).append(count)
        def qualifies(vals):
            if level == 0:
                return None in vals
            positive = any(x is not None and x > 0 for x in vals[1:-1])
            if level == 1:
                return vals[-1] == 0 and any(x is not None and x > 0 for x in vals[:-1])
            return (vals[0] is None or vals[0] < 0) and vals[-1] is not None and vals[-1] >= 0 and positive
        yield rows, sum(qualifies(vals) for vals in by.values())


def check(i, raw, hidden=False):
    """Separate reference implementations from local delivery functions."""
    level, task = divmod(i, 4)
    if not task:
        return sql.valid(raw, sql_fixture(level, hidden), strict=True)
    try:
        value = json.loads(extract(raw, FAMILIES[task]))
    except (ValueError, RecursionError):
        return False
    if task == 1:
        rows = RECORDS[level]
        last = {k: next(v for j, v in reversed(rows) if j == k) for k, _ in rows}
        ok = {k for k, v in last.items() if type(v) is int and v >= 0}
        goal = [sum(last[k] for k in ok), sorted(set(last)-ok)]
    elif task == 2:
        cap, items = LOADS[level]
        records = []
        for bits in product([0,1], repeat=len(items)):
            ids = [k for k, x in enumerate(bits) if x]
            tm = sum(items[k][0] for k in ids)
            if tm <= cap and all(items[k][2] == -1 or bits[items[k][2]] for k in ids):
                records.append((-sum(items[k][1] for k in ids), tm, ids))
        goal = min(records)[2]
    else:
        if type(value) is not list or not 1 <= len(value) <= 4:
            return False
        for rows in value:
            if type(rows) is not list or not 1 <= len(rows) <= 4:
                return False
            for row in rows:
                if type(row) is not list or len(row) != 2 or row[0] not in ("a", "b"):
                    return False
                v = row[1]
                if not (type(v) is bool or v is None or type(v) is int and -1 <= v <= 2):
                    return False
        return all(any(ledger(rows, m) != ledger(rows) for rows in value) for m in MUTANTS[level])
    return json.dumps(goal) == json.dumps(value)


def jobs():
    """Trusted typed handlers. Neither sees an oracle or a solution."""
    result = []
    for i, task in enumerate(TASKS):
        level, family = divmod(i, 4)
        local = None
        if family == 1:
            local = lambda n=level: json.dumps(reconcile(RECORDS[n]))
        if family == 2:
            local = lambda n=level: json.dumps(ci_plan(*LOADS[n]))
        result.append((FAMILIES[family], task, local, lambda s, j=i: check(j, s)))
    return result


def calibration():
    """Only paired public SQL and testing signals from prior calls, no hidden labels."""
    return {a: [old.public(stage, i, a) for stage, length in (("dev",4), ("test",12))
                for i in range(length) if i%4 in (0,3)] for a in MODELS}


def live():
    """Collect only six remote task pairs. Local work never goes to the API."""
    OUT.mkdir(parents=True, exist_ok=True)
    key = os.getenv("RELAY_BEIJING_KEY") or getpass("Beijing key (hidden): ")
    if not set(MODELS.values()) <= set(old.catalog(key)) or list(OUT.glob("*.pending")):
        raise ValueError("unavailable")
    def send(i, a, brief):
        file = OUT/f"{i}-{a}.json"
        if not file.exists():
            if sum(Decimal(read(f)["cash"]) for f in OUT.glob("*-?.json")) >= Decimal(".1"):
                raise RuntimeError("fee stop")
            pending = file.with_suffix(".pending")
            write(pending, {})
            receipt = request(DB, key, a, brief)
            receipt["prompt"] = p.digest(brief.encode())
            pending.write_text(json.dumps(receipt), encoding="utf8")
            pending.rename(file)
        r = read(file)
        if r["prompt"] != p.digest(brief.encode()) or r["model"] != MODELS[a]:
            raise ValueError("changed request")
        return r
    plan, _ = verified_batch(calibration(), jobs(), send)
    file = OUT/"locked.json"
    if not file.exists():
        write(file, plan)
    if read(file) != plan:
        raise ValueError("changed plan")
    for i in range(12):
        if i%4 in (0,3):
            for a in MODELS:
                send(i,a,TASKS[i])


if __name__ == "__main__":
    if sys.argv[1:] == ["--paid"]:
        live()
    elif sys.argv[1:] == ["--direct"]:
        run("direct", specs=TASKS, out=OUT)
    elif sys.argv[1:] == ["--rescue"]:
        run("rescue", read(OUT/"locked.json")["host"], specs=TASKS, out=OUT)
