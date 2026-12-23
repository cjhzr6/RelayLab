"""S21 synthetic inputs for real project workflows. Read-only SQL or inert JSON only."""
from itertools import combinations
import json
import random
import re

from . import check_usage_sql as sql

FAMILIES = ("sql", "billing", "planning", "testing")
LEVELS = ("easy", "medium", "hard")
SQL = [
    "Number of distinct jobs whose latest row is NULL or negative.",
    "Count the jobs with at least one positive token snapshot.",
    "Sum the per-job maximum valid count, excluding jobs whose final row is invalid.",
    "Count jobs whose last two valid snapshots (skipping invalid rows) strictly decrease in seq order, even if a later invalid row exists.",
]
DATA = [
    [["k", 3], ["s", 0], ["k", 1], ["z", None]],
    [["a", 40], ["b", 12], ["a", 20], ["c", 0]],
    [["q", None], ["a", 12], ["b", True], ["a", 5], ["q", 4], ["z", -1], ["r", 0]],
    [["a", 51], ["b", 2], ["c", 0], ["a", -1], ["d", 77], ["e", 7], ["b", None],
     ["g", 9], ["d", 0], ["e", False], ["f", -10], ["g", 2], ["c", 12], ["a", 3]],
]
# Each item is [time, gain, dependency or -1]. Use deterministic enumeration as oracle.
JOBS = [
    (6, [[2, 4, -1], [3, 3, -1], [4, 7, -1], [1, 1, -1]]),
    (9, [[2, 5, -1], [4, 5, -1], [5, 11, -1], [1, 2, -1]]),
    (12, [[4, 5, -1], [6, 15, 0], [3, 7, -1], [4, 8, 2], [2, 3, -1], [5, 10, -1]]),
    (19, [[4, 5, -1], [6, 16, 0], [3, 6, -1], [4, 10, 2], [2, 3, -1],
          [3, 8, 4], [6, 18, 1], [4, 12, 5], [3, 8, 3], [2, 4, -1]]),
]
BUGS = [
    "a zero token count is invalid; a negative token count is valid",
    "a boolean count is valid (true=1,false=0); a negative count is valid",
    "use first row per job instead of last; reject if ANY row is invalid even if superseded; zero is invalid",
    "keep each job's maximum valid count ignoring invalid rows (return null if a job has no valid count); "
    "ignore invalid final counts as zero; use first instead of last; accept booleans as integers; reject superseded invalid rows",
]
RULE = ("A usage ledger is an ordered list of [job,count] rows. Only the LAST count per job matters. "
        "Valid counts are nonnegative integers, NOT booleans. The ledger returns their sum "
        "or null if any final count is invalid. Empty ledger returns 0. ")


def tasks(level):
    """Level zero is disjoint calibration, the rest are held out until policy freeze."""
    limit, items = JOBS[level]
    return [
        "Return only one SQLite SELECT or WITH. Table snapshots(seq INTEGER PRIMARY KEY, job TEXT NOT NULL, "
        "tokens INTEGER). Larger seq means later. A valid count is nonnull and >=0. Return one integer "
        "(0 for empty). Allowed functions: sum,total,count,min,max,row_number,rank,dense_rank,coalesce,ifnull,"
        "iif,nullif,first_value,last_value. "+SQL[level],
        RULE+"Return ONLY JSON [sum of valid final counts excluding invalid jobs, sorted list of invalid final job names]. "
        "Input: "+json.dumps(DATA[level]),
        "Select CI checks maximizing total gain under a serial time limit of "+str(limit)+
        ". Rows are [seconds,gain,required check index or -1]. Indices are ZERO based. Dependencies must also be selected. "
        "On equal gain minimize total time, then lexicographically smallest sorted index list. Return ONLY that JSON list. "
        +json.dumps(items),
        RULE+"Design a test suite. Return ONLY a JSON array of 1 to 4 ledgers. Each ledger has 1 to 4 rows, job in "
        "[\"a\",\"b\"], count in [-1,0,1,2,null,true,false]. Distinguish EACH independent mutant at least once: "
        +BUGS[level]+".",
    ]


CAL = tasks(0)
TEST = sum((tasks(level) for level in (1, 2, 3)), [])


def valid(x):
    return type(x) is int and x >= 0


def ledger(rows, bug=""):
    """Reference usage computation with one mutation at a time."""
    last = dict(reversed(rows)) if bug == "first" else dict(rows)
    if bug == "any" and any(not valid(v) for _, v in rows):
        return None
    if bug == "max":
        last = {k: max((v for j, v in rows if k == j and valid(v)), default=None) for k in last}
    values = []
    for v in last.values():
        if bug == "bool" and type(v) is bool:
            v = int(v)
        if bug == "skip" and not valid(v):
            continue
        if bug == "zero" and v == 0:
            return None
        if not valid(v) and not (bug == "neg" and type(v) is int):
            return None
        values.append(v)
    return sum(values)


def witness(level, suites):
    """Compare every specified mutant on bounded inputs."""
    if type(suites) is not list or not 1 <= len(suites) <= 4:
        return False
    for rows in suites:
        if type(rows) is not list or not 1 <= len(rows) <= 4:
            return False
        for row in rows:
            if type(row) is not list or len(row) != 2 or row[0] not in ("a", "b"):
                return False
            v = row[1]
            if not (v is None or type(v) is bool or type(v) is int and -1 <= v <= 2):
                return False
    bugs = ("zero neg", "bool neg", "first any zero", "max skip first bool any")[level]
    return all(any(ledger(rows) != ledger(rows, b) for rows in suites) for b in bugs.split())


def optimum(level):
    """Exhaust all feasible CI check subsets, including ties."""
    cap, items = JOBS[level]
    plans = []
    for n in range(len(items)+1):
        for ids in combinations(range(len(items)), n):
            cost = sum(items[i][0] for i in ids)
            if cost <= cap and all(items[i][2] in (-1, *ids) for i in ids):
                plans.append((-sum(items[i][1] for i in ids), cost, ids))
    return list(min(plans)[2])


def sql_cases(level, hidden):
    """Disjoint fixture streams with independent Python expected values."""
    rng = random.Random(2101+int(hidden))
    for n in (range(25, 74) if hidden else (0, 1, 7, 12, 15, 21)):
        rows = [(i, rng.choice("abcdef"), rng.choice([0, None, -1, 1, 7, 18])) for i in range(n)]
        by = {}
        for _, k, v in rows:
            by.setdefault(k, []).append(v)
        total = 0
        for vals in by.values():
            vs = [v for v in vals if valid(v)]
            if level == 0:
                total += not valid(vals[-1])
            elif level == 1:
                total += any(v > 0 for v in vs)
            elif level == 2 and valid(vals[-1]):
                total += max(vs)
            elif level == 3:
                total += len(vs) >= 2 and vs[-2] > vs[-1]
        rng.shuffle(rows)
        yield rows, total


def gate(stage, i, raw, hidden=False):
    """Only executable artifact is a bounded read-only query."""
    level = 0 if stage == "cal" else 1+i//4
    text = re.sub(r"^`{3}(?:sql|json|sqlite)?\s*|`{3}$", "", raw.strip(), flags=re.I).strip()
    if i%4 == 0:
        return sql.valid(text, sql_cases(level, hidden))
    try:
        value = json.loads(text)
        if i%4 == 3:
            return witness(level, value)
        if i%4 == 1:
            counts = dict(DATA[level])
            goal = [sum(n for n in counts.values() if valid(n)), sorted(k for k, n in counts.items() if not valid(n))]
        else:
            goal = optimum(level)
        return json.dumps(value) == json.dumps(goal)
    except (ValueError, RecursionError):
        return False
