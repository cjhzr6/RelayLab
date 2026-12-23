"""S18 fresh requirements. No generated program execution."""
import json
import re
import sqlite3
from itertools import groupby
from .sql_tasks import RULES, evaluate, fixtures
from .paired_stress import probe

SQL = [
    "Return id and sum of refunded cents for each user with at least one refund but no pending event. Order by id.",
    "Return each user id and count of days where their daily net is strictly negative. Include idle users. Order by id.",
    "For every user return id and longest consecutive run of calendar days with at least one paid event. Include zero. Order by id.",
    "Return id of each paid event whose immediately previous event for that user was a refund (pending breaks adjacency). Order within user by day,id. Output ordered by event id.",
    "Return user_id and lower median paid cents for each paying user. Use sorted element at one-based position floor((n+1)/2). Order by user_id.",
    "Per user count individual events that move cumulative net from nonnegative to strictly negative. Start at zero, order by day,id. Output user id,count including idle users, by id.",
    "For each user having a refund, find their first refund by day,id. Output user id and sum of paid cents strictly AFTER this event in day,id order, zero if none. Order by user id.",
    "For each user with a paid event output id and maximum gap in calendar days between adjacent distinct paid days. If only one day, gap is zero. Order by id.",
]
MUT = [
    "The sum of elements is >= 5. Mutants: >5 instead; sum of absolute values >=5; any element >=5.",
    "Two equal elements occur at indices exactly two apart. Mutants: adjacent instead; any repeated value; compare only the first and third if present.",
    "Starting at zero, all inclusive prefix sums are in [-5,5]. Mutants: check only final sum; bounds are strict; ignore the lower bound.",
    "The list contains a strictly increasing contiguous triple. Mutants: allow equality; allow noncontiguous triples; check only the last triple.",
]
PREFIX = ("Design mutation tests. Return only a JSON array of 1..3 test inputs. Each input is an "
          "array of 1..6 integers in [-5,5]. Each mutant must yield a different boolean from "
          "the correct predicate on at least one input. Correct predicate: ")
TASKS = [RULES+"\n"+q for q in SQL] + [PREFIX+q for q in MUT]


def oracle(i, data):
    """Compute rows by scanning each user's event stream in Python."""
    out = []
    for u in sorted(data["users"]):
        stream = sorted((day, k, cents, status) for k, uid, day, cents, status in data["orders"] if uid == u)
        paid = sorted(c for _, _, c, s in stream if s == "paid")
        days = sorted({d for d, _, _, s in stream if s == "paid"})
        refunds = [c for _, _, c, s in stream if s == "refund"]
        if i == 0 and refunds and all(s != "pending" for _, _, _, s in stream):
            out.append((u, sum(refunds)))
        if i == 1 or i == 5:
            daily = {}
            balance = drops = 0
            for day, _, cents, status in stream:
                amount = {"paid": cents, "refund": -cents, "pending": 0}[status]
                daily[day] = daily.get(day, 0)+amount
                drops += int(balance >= 0 > balance+amount)
                balance += amount
            out.append((u, drops if i == 5 else sum(v < 0 for v in daily.values())))
        if i == 2:
            runs = groupby(enumerate(days), key=lambda t: t[1]-t[0])
            out.append((u, max((len(list(g)) for _, g in runs), default=0)))
        if i == 3:
            out.extend((b[1],) for a, b in zip(stream, stream[1:]) if a[3] == "refund" and b[3] == "paid")
        if i == 4 and paid:
            out.append((u, paid[(len(paid)-1)//2]))
        if i == 6 and refunds:
            idx = next(j for j, e in enumerate(stream) if e[3] == "refund")
            out.append((u, sum(c for _, _, c, s in stream[idx+1:] if s == "paid")))
        if i == 7 and paid:
            out.append((u, max((b-a for a, b in zip(days, days[1:])), default=0)))
    return sorted(out)


def mutant(i, x):
    """Return a bitmask of mutants distinguished by one valid test."""
    if i == 8:
        truth = sum(x) >= 5
        bugs = [sum(x) > 5, sum(map(abs, x)) >= 5, max(x) >= 5]
    elif i == 9:
        truth = any(a == b for a, b in zip(x, x[2:]))
        bugs = [any(a == b for a, b in zip(x, x[1:])), len(set(x)) < len(x),
                len(x) >= 3 and x[0] == x[2]]
    elif i == 10:
        sums = [sum(x[:j+1]) for j in range(len(x))]
        truth = max(map(abs, sums)) <= 5
        bugs = [abs(sums[-1]) <= 5, max(map(abs, sums)) < 5, max(sums) <= 5]
    else:
        triples = list(zip(x, x[1:], x[2:]))
        truth = any(a < b < c for a, b, c in triples)
        bugs = [any(a <= b <= c for a, b, c in triples),
                any(a < x[j] < c for j in range(len(x)) for a in x[:j] for c in x[j+1:]),
                len(x) >= 3 and x[-3] < x[-2] < x[-1]]
    return sum(1 << j for j, b in enumerate(bugs) if truth != b)


def passed(i, answer, hidden=False):
    """Public SQL gate and disjoint stress seeds. Mutants have exhaustive public checks."""
    raw = re.sub(r"^`{3}(?:sql|json)?\s*|`{3}$", "", answer.strip(), flags=re.I).strip()
    try:
        if i < 8:
            cases = (fixtures()[1]+[probe(s) for s in range(4100, 4164)] if hidden
                     else fixtures()[0]+[probe(s) for s in range(3100, 3106)])
            return all(evaluate(raw, data) == oracle(i, data) for data in cases)
        tests = json.loads(raw)
        if type(tests) is not list or not 1 <= len(tests) <= 3:
            return False
        mask = 0
        for x in tests:
            if type(x) is not list or not 1 <= len(x) <= 6 or any(type(t) is not int or abs(t)>5 for t in x):
                return False
            mask |= mutant(i, x)
        return mask == 7
    except (sqlite3.Error, ValueError, OverflowError, RecursionError):
        return False
