"""Small, local alternatives to model calls for structured data only."""
import json
import re


def reconcile(rows):
    """Compute confirmed final charges and unresolved IDs in a single pass."""
    latest = {}
    for key, value in rows:
        if not isinstance(key, str):
            raise ValueError("expected job IDs")
        latest[key] = value
    invalid = sorted(k for k, v in latest.items() if type(v) is not int or v < 0)
    return [sum(v for v in latest.values() if type(v) is int and v >= 0), invalid]


def ci_plan(cap, items):
    """Exact dependency-closed knapsack for small topologically ordered CI sets."""
    if type(cap) is not int or cap < 0 or len(items) > 18:
        raise ValueError("unsupported budget or size")
    for i, (cost, gain, dep) in enumerate(items):
        if (any(type(x) is not int for x in (cost, gain, dep)) or cost < 0 or
                gain < 0 or not -1 <= dep < i):
            raise ValueError("expected a backward dependency")
    best = (0, 0, ())

    def walk(i, cost, gain, chosen):
        nonlocal best
        if i == len(items):
            best = min(best, (-gain, cost, chosen))
            return
        walk(i+1, cost, gain, chosen)
        dt, extra, dep = items[i]
        if cost+dt <= cap and (dep == -1 or dep in chosen):
            walk(i+1, cost+dt, gain+extra, chosen+(i,))

    walk(0, 0, 0, ())
    return list(best[2])


def extract(raw, family):
    """Normalize a single final fenced JSON value. Never evaluate free-form code."""
    if family not in ("billing", "planning", "testing") or len(raw) > 20000:
        return raw
    parts = re.findall(r"`{3}(?:json)?\s*(.*?)\s*`{3}", raw, re.S | re.I)
    if len(parts) == 1 and raw.strip().endswith("```"):
        raw = parts[0]
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        return raw
    if family == "billing" and type(value) is dict and set(value) == {"sum", "invalid_jobs"}:
        return json.dumps([value["sum"], value["invalid_jobs"]])
    return raw
