"""Small multiple-choice knapsack over paired, public gate outcomes only."""
from math import isfinite

from .coverage import eligible


def options(cal, family):
    """Estimate complete routes by replay, preserving correlated errors."""
    if not cal["Q"] or len(cal["Q"]) != len(cal["D"]):
        raise ValueError("paired records required")
    pairs = []
    seen = set()
    for q, d in zip(cal["Q"], cal["D"]):
        if not q["prompt"] or q["prompt"] in seen or q["prompt"] != d["prompt"] or q["family"] != d["family"]:
            raise ValueError("duplicate or unpaired calibration")
        seen.add(q["prompt"])
        if q["family"] != family:
            continue
        for r in (q, d):
            if (type(r["gate"]) is not bool or not isfinite(r["seconds"]) or r["seconds"] <= 0
                    or not isfinite(float(r["cash"])) or float(r["cash"]) < 0):
                raise ValueError("bad observation")
        pairs.append({"Q": q, "D": d})
    if not pairs:
        return {}
    result = {}
    for route in ("Q", "D", "QD", "DQ"):
        wins, seconds, cash = 0, 0.0, 0.0
        for pair in pairs:
            for arm in route:
                row = pair[arm]
                seconds += row["seconds"]
                cash += float(row["cash"])
                if not eligible(row):
                    break
                if row["gate"]:
                    wins += 1
                    break
        n = len(pairs)
        utility = (wins - .01 * seconds - 10 * cash) / n
        result[route] = dict(samples=n, passes=wins, mean_seconds=round(seconds/n, 4),
                             mean_cny=round(cash/n, 9), utility=round(utility, 9))
    return result


def plan(cal, families, calls, retries=0):
    """Maximize total estimated net passes under worst-case call and retry caps."""
    if type(calls) is not int or not 0 <= calls <= 24 or type(retries) is not int or not 0 <= retries <= 3:
        raise ValueError("invalid limits")
    if len(families) > 12:
        raise ValueError("batch too large")
    evidence = {f: options(cal, f) for f in dict.fromkeys(families)}
    states = {(0, 0): (0, ())}
    for family in families:
        after = {}
        for (used, extra), (score, path) in states.items():
            for route, record in {"": {"utility": 0}, **evidence[family]}.items():
                key = (used + len(route), extra + (len(route) == 2))
                if key[0] > calls or key[1] > retries:
                    continue
                value = score + round(record["utility"] * 10**9)
                candidate = value, path + (route,)
                # Prefer earlier tasks on exact ties, independent of dict ordering.
                if key not in after or candidate > after[key]:
                    after[key] = candidate
        states = after
    best = max(states, key=lambda k: (states[k][0], -k[0], -k[1]))
    return dict(routes=list(states[best][1]), max_calls=best[0], max_retries=best[1],
                evidence=evidence)
