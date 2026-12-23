"""S17. Public specifications, independent oracles, no generated Python."""
import json
import re
import sqlite3

from .sql_tasks import fixtures, RULES, evaluate

SQL = [
    "For every user output id, number of distinct refund days with no paid event for that user that day. Order by id.",
    "Per user, sort paid rows by day,id. Return user_id,id of first paid event bringing cumulative paid cents strictly above 1500. Omit if none. Order by user_id.",
    "For each user return id, earliest end day (1..31) maximizing net in [end-2,end], that maximum. Include empty windows and users, days before 1 contribute zero. Order by id.",
    "A session is a maximal run of distinct paid days for one user separated by gaps <=2. Return user_id,start_day,end_day for that user's session with most distinct days, then greatest paid sum, then earliest start. Omit users with no paid rows. Order by user_id.",
    "Return each user id, max drawdown of cumulative net across individual events ordered by day,id. Drawdown is earlier peak minus later balance. Include initial zero and allow zero loss. Order by id.",
    "Process paid/refund events per user in day,id order. Each refund consumes one oldest unmatched earlier paid event regardless of amount, or is ignored if none. Return remaining paid event IDs (one column) sorted ascending globally. No JSON or string aggregation functions.",
]
JSON = [
    "Design mutation tests. Return only JSON array of at most 3 inputs. Each input is a list of 1..5 signed integer charges in [-10,10]. Correct predicate: running sum from 0 never exceeds 10 (may go negative). Distinguish EACH mutant at least once: check final sum only; forbid equality too; clamp running sum to zero after each negative balance.",
    "Design mutation tests. Return only JSON array of at most 3 inputs. Each input is a list of 1..5 strictly increasing integer timestamps in [0,12]. Correct predicate: some 3 events fit in a half-open interval of width 5. Distinguish EACH mutant: closed interval; fixed buckets [0,5),[5,10),... only; only first triple; allow two events instead.",
]
TASKS = [RULES + "\n" + q for q in SQL] + JSON


def oracle(i, data):
    """Compute SQL answers by ordered scans."""
    result = []
    for u in sorted(data["users"]):
        events = sorted((d, k, c if s == "paid" else -c, s)
                        for k, uid, d, c, s in data["orders"] if u == uid and s != "pending")
        paid = {d for d, _, _, s in events if s == "paid"}
        if i == 0:
            result.append((u, len({d for d, _, _, s in events if s == "refund"} - paid)))
        if i == 1:
            total = 0
            for _, k, c, s in events:
                if s == "paid":
                    total += c
                    if total > 1500:
                        result.append((u, k))
                        break
        if i == 2:
            net, neg = max((sum(c for d, _, c, _ in events if t-2 <= d <= t), -t)
                           for t in range(1, 32))
            result.append((u, -neg, net))
        if i == 3 and paid:
            groups = []
            for d in sorted(paid):
                if not groups or d > groups[-1][-1]+2:
                    groups.append([])
                groups[-1].append(d)
            best = max(groups, key=lambda g: (len(g), sum(c for d, _, c, s in events
                                                          if d in g and s == "paid"), -g[0]))
            result.append((u, best[0], best[-1]))
        if i == 4:
            balance = peak = loss = 0
            for _, _, c, _ in events:
                balance += c
                peak = max(peak, balance)
                loss = max(loss, peak-balance)
            result.append((u, loss))
        if i == 5:
            queue = []
            for _, k, _, s in events:
                if s == "paid":
                    queue.append(k)
                elif queue:
                    queue.pop(0)
            result.extend((k,) for k in queue)
    return sorted(result)


def kills(i, x):
    """Compute distinguishing cases without running submitted code."""
    if i == 6:
        sums = [sum(x[:j+1]) for j in range(len(x))]
        correct = max(sums) <= 10
        mutants = [sums[-1] <= 10, max(sums) < 10,
                   all(sum(x[a:b]) <= 10 for a in range(len(x)) for b in range(a+1, len(x)+1))]
    else:
        gaps = [b-a for a, b in zip(x, x[2:])]
        correct = any(g < 5 for g in gaps)
        mutants = [5 in gaps or correct, any(a//5 == b//5 for a, b in zip(x, x[2:])),
                   bool(gaps and gaps[0] < 5), any(b-a < 5 for a, b in zip(x, x[1:]))]
    return {j for j, val in enumerate(mutants) if correct != val}


def check(i, raw, hidden=False):
    """Return only a public failure category or final binary audit."""
    raw = re.sub(r"^\x60{3}(?:sql|json)?\s*|\x60{3}$", "", raw.strip(), flags=re.I).strip()
    try:
        if i < 6:
            for data in fixtures()[int(hidden)]:
                if evaluate(raw, data) != oracle(i, data):
                    return "wrong rows or ordering"
        else:
            cases = json.loads(raw)
            if not isinstance(cases, list) or not 1 <= len(cases) <= 3:
                return "invalid cases"
            found = set()
            for x in cases:
                if not isinstance(x, list) or not 1 <= len(x) <= 5 or any(
                        type(k) is not int or not -10 <= k <= 12 for k in x):
                    return "invalid input"
                if (i == 6 and max(x) > 10) or (i == 7 and (min(x) < 0 or sorted(set(x)) != x)):
                    return "invalid input"
                found |= kills(i, x)
            if not set(range((3 + i-6) if hidden else 2)) <= found:
                return "missed mutants"
        return "pass"
    except (sqlite3.Error, ValueError, OverflowError, RecursionError):
        return "unsupported or invalid syntax"
